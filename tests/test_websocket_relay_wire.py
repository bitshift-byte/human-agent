from __future__ import annotations

import asyncio
import json
import unittest
from http import HTTPStatus
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

from human_agent.adapters.peer_space.identity_crypto import PeerIdentity, verify_card
from human_agent.adapters.peer_space.ws_relay import WsRelayWire
from scripts.peer_relay_server import start_relay


ROOM = "a" * 64
OTHER_ROOM = "b" * 64


def card(peer_id: str, room: str = ROOM) -> dict:
    return {
        "v": 1, "room": room,
        "profile": {"peer_id": peer_id, "name": peer_id, "title": "", "capabilities": ["research"]},
        "signing_key": "A" * 43, "exchange_key": "B" * 43, "signature": "C" * 86,
    }


def envelope(sender: str, recipient: str, room: str = ROOM) -> dict:
    return {
        "v": 1, "room": room, "id": "frame-1", "sender": sender, "recipient": recipient,
        "kind": "request", "issued_at": 1, "body": "1az5CZtOGIcVmQXlrj0K4iBK5p8",
        "signature": "D" * 86, "nonce": "F" * 16,
    }


async def wait_for(condition) -> None:
    async with asyncio.timeout(5):
        while not condition():
            await asyncio.sleep(0.01)


class WebsocketRelayWireTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.server = await start_relay("127.0.0.1", 0)
        self.addAsyncCleanup(self._stop_server)
        self.port = self.server.sockets[0].getsockname()[1]
        self.url = f"ws://127.0.0.1:{self.port}"

    async def _stop_server(self) -> None:
        self.server.close()
        await self.server.wait_closed()

    async def _wire(self, peer_id: str, room: str = ROOM, *, reject: str = ""):
        wire = WsRelayWire(SimpleNamespace(relay_url=self.url))
        self.addAsyncCleanup(wire.close)
        received: asyncio.Queue[dict] = asyncio.Queue()

        def check_card(candidate: dict):
            chosen = candidate["profile"]["peer_id"]
            return chosen if chosen != reject else None

        async def handle(message: dict) -> bool:
            await received.put(message)
            return True

        await wire.start(card(peer_id, room), check_card, handle)
        await wait_for(wire.connected)
        return wire, received

    async def test_routes_untouched_ciphertext_to_an_accepted_peer(self) -> None:
        first, _ = await self._wire("alice")
        second, second_received = await self._wire("bob")
        other, other_received = await self._wire("eve", OTHER_ROOM)
        await wait_for(lambda: first.online() == ("bob",) and second.online() == ("alice",))
        self.assertEqual(other.online(), ())
        request = envelope("alice", "bob")
        self.assertTrue(await first.send("bob", request))
        self.assertEqual(await asyncio.wait_for(second_received.get(), 2), request)
        self.assertFalse(await first.send("eve", envelope("alice", "eve")))
        self.assertTrue(other_received.empty())

    async def test_public_observation_retains_its_signed_broadcast_header(self) -> None:
        first, _ = await self._wire("alice")
        _, received = await self._wire("bob")
        await wait_for(lambda: first.online() == ("bob",))
        pulse = dict(envelope("alice", "bob"), recipient=None, kind="observation",
                     body={"capability": "research", "observation_id": "done_42"})
        pulse.pop("nonce")
        self.assertTrue(await first.send("bob", pulse))
        self.assertEqual(await asyncio.wait_for(received.get(), 2), pulse)

    async def test_real_signed_card_and_encrypted_payload_survive_relay_transit(self) -> None:
        with TemporaryDirectory() as folder:
            path = Path(folder)
            alpha = PeerIdentity.load(path / "alpha")
            beta = PeerIdentity.load(path / "beta")
        cards = {identity.peer_id: identity.card(ROOM, name, "", ("research",))
                 for identity, name in [(alpha, "Alice"), (beta, "Bob")]}
        plaintext = {"instruction": "只在目标端可见的测试资料"}
        received: asyncio.Queue[tuple[dict, dict]] = asyncio.Queue()

        async def start(identity):
            wire = WsRelayWire(SimpleNamespace(relay_url=self.url))
            self.addAsyncCleanup(wire.close)
            verified = {}

            def accept(raw):
                peer = verify_card(raw, ROOM)
                verified[peer.profile.peer_id] = peer
                return peer.profile.peer_id

            async def receive(raw):
                await received.put((raw, identity.open(raw, ROOM, verified[raw["sender"]])))
                return True

            await wire.start(cards[identity.peer_id], accept, receive)
            return wire

        left = await start(alpha)
        right = await start(beta)
        await wait_for(lambda: left.online() == (beta.peer_id,) and right.online() == (alpha.peer_id,))
        sealed = alpha.seal(ROOM, verify_card(cards[beta.peer_id], ROOM), "request", "fixture", plaintext)
        self.assertNotIn(plaintext["instruction"], json.dumps(sealed, ensure_ascii=False))
        self.assertTrue(await left.send(beta.peer_id, sealed))
        self.assertEqual(await asyncio.wait_for(received.get(), 2), (sealed, plaintext))

    async def test_refuses_to_send_plaintext_dialogues_before_the_network_boundary(self) -> None:
        client, _ = await self._wire("alice")
        _, received = await self._wire("bob")
        await wait_for(lambda: client.online() == ("bob",))
        good = envelope("alice", "bob")
        self.assertFalse(await client.send("bob", dict(good, body={"instruction": "private fixture"})))
        self.assertFalse(await client.send("bob", dict(good, debug_context="private fixture")))
        self.assertTrue(await client.send("bob", good))
        self.assertEqual(await asyncio.wait_for(received.get(), 2), good)

    async def test_unaccepted_cards_cannot_send_application_envelopes(self) -> None:
        _, right_queue = await self._wire("bob", reject="alice")
        left, _ = await self._wire("alice")
        await wait_for(lambda: left.online() == ("bob",))
        self.assertTrue(await left.send("bob", envelope("alice", "bob")))
        with self.assertRaises(TimeoutError):
            await asyncio.wait_for(right_queue.get(), 0.15)

    async def test_rejects_plaintext_dialogues_even_on_a_direct_relay_connection(self) -> None:
        receiver, messages = await self._wire("bob")
        async with connect(self.url, proxy=None) as client:
            await client.send(json.dumps({"op": "join", "card": card("alice")}))
            self.assertEqual(json.loads(await client.recv())["op"], "joined")
            await wait_for(lambda: receiver.online() == ("alice",))
            malformed = dict(envelope("alice", "bob"), body={"instruction": "private fixture"})
            await client.send(json.dumps({"op": "send", "to": "bob", "envelope": malformed}))
            try:
                while True:
                    await asyncio.wait_for(client.recv(), 2)
            except ConnectionClosed as exc:
                self.assertEqual(exc.rcvd.code, 1008)
        self.assertTrue(messages.empty())

    async def test_direct_connection_cannot_route_to_a_different_room(self) -> None:
        _, remote_received = await self._wire("bob", OTHER_ROOM)
        async with connect(self.url, proxy=None) as client:
            await client.send(json.dumps({"op": "join", "card": card("alice")}))
            self.assertEqual(json.loads(await client.recv())["op"], "joined")
            await client.send(json.dumps({"op": "send", "to": "bob", "envelope": envelope("alice", "bob")}))
            with self.assertRaises(TimeoutError):
                await asyncio.wait_for(remote_received.get(), 0.15)

    async def test_reconnect_rebuilds_presence_after_relay_restart(self) -> None:
        left, _ = await self._wire("alice")
        right, queue = await self._wire("bob")
        await wait_for(lambda: left.online() == ("bob",))
        await self._stop_server()
        await wait_for(lambda: not left.connected() and not right.connected())
        self.assertEqual(left.online(), ())
        self.server = await start_relay("127.0.0.1", self.port)
        await wait_for(lambda: left.online() == ("bob",) and right.online() == ("alice",))
        message = envelope("alice", "bob")
        self.assertTrue(await left.send("bob", message))
        self.assertEqual(await asyncio.wait_for(queue.get(), 2), message)

    async def test_refuses_remote_plaintext_websocket(self) -> None:
        with self.assertRaises(ValueError):
            WsRelayWire(SimpleNamespace(relay_url="ws://example.invalid:8764"))

    async def test_does_not_follow_http_redirect(self) -> None:
        redirected = asyncio.Event()
        received_upgrade = asyncio.Event()

        async def target(connection):
            redirected.set()
            await connection.wait_closed()

        async with serve(target, "127.0.0.1", 0) as destination:
            redirect_port = destination.sockets[0].getsockname()[1]

            def location(connection, _request):
                received_upgrade.set()
                response = connection.respond(HTTPStatus.TEMPORARY_REDIRECT, "")
                response.headers["Location"] = f"ws://127.0.0.1:{redirect_port}"
                return response

            async with serve(target, "127.0.0.1", 0, process_request=location) as origin:
                redirecting_port = origin.sockets[0].getsockname()[1]
                wire = WsRelayWire(SimpleNamespace(relay_url=f"ws://127.0.0.1:{redirecting_port}"))

                async def handle(_message):
                    return True

                try:
                    await wire.start(card("alice"), lambda candidate: candidate["profile"]["peer_id"], handle)
                    await asyncio.wait_for(received_upgrade.wait(), 2)
                    with self.assertRaises(TimeoutError):
                        await asyncio.wait_for(redirected.wait(), 0.15)
                    self.assertFalse(wire.connected())
                finally:
                    await wire.close()
