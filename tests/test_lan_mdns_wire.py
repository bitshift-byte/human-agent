from __future__ import annotations

import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from typing import Any
from uuid import uuid4

from human_agent.adapters.peer_space.lan_mdns import LanMdnsWire, _Route, _interfaces


def _card(peer_id: str, room: str, key_byte: str) -> dict[str, Any]:
    return {
        "v": 1,
        "room": room,
        "profile": {"peer_id": peer_id, "name": peer_id, "title": "", "capabilities": ["research"]},
        "signing_key": key_byte * 32,
        "exchange_key": key_byte * 32,
        "signature": "fixture",
    }


async def _until(predicate, seconds: float = 12) -> None:
    async with asyncio.timeout(seconds):
        while not predicate():
            await asyncio.sleep(0.05)


class LanMdnsWireTest(unittest.IsolatedAsyncioTestCase):
    async def test_discovers_same_room_and_delivers_over_the_direct_websocket(self) -> None:
        room = uuid4().hex
        configuration = SimpleNamespace(lan_interfaces=("127.0.0.1",))
        first, second, outsider = (LanMdnsWire(configuration) for _ in range(3))
        for wire in (first, second, outsider):
            self.addAsyncCleanup(wire.close)
        received = []
        routed_cards = []
        blocked = set()

        def accept(card):
            peer_id = card["profile"]["peer_id"]
            routed_cards.append(peer_id)
            if card["signature"] != "fixture" or peer_id in blocked:
                return None
            return peer_id

        async def receive(message):
            received.append(message)
            return message.get("approved_fixture") is True

        await first.start(_card("fixture-first", room, "ab"), accept, receive)
        await second.start(_card("fixture-second", room, "bd"), accept, receive)
        await outsider.start(_card("fixture-outsider", uuid4().hex, "ad"), accept, receive)
        self.assertTrue(all(wire.connected() for wire in (first, second, outsider)))
        await _until(lambda: first.online() == ("fixture-second",) and second.online() == ("fixture-first",))
        self.assertEqual(outsider.online(), ())
        self.assertNotIn("fixture-outsider", routed_cards)

        payload = {"approved_fixture": True, "id": "opaque-envelope"}
        self.assertTrue(await first.send("fixture-second", payload))
        self.assertEqual(received, [payload])
        self.assertFalse(await first.send("fixture-outsider", payload))

        blocked.add("fixture-second")
        self.assertFalse(await first.send("fixture-second", payload))
        self.assertEqual(received, [payload])

        await second.close()
        await _until(lambda: not first.online())
        self.assertFalse(await first.send("fixture-second", payload))

    async def test_resumes_discovery_after_selected_interface_returns(self) -> None:
        configuration = SimpleNamespace(lan_interfaces=("127.0.0.1",))
        interfaces = _interfaces(configuration.lan_interfaces)
        wire = LanMdnsWire(configuration)
        current = interfaces

        async def receive(_message):
            return True

        with (
            patch("human_agent.adapters.peer_space.lan_mdns._INTERFACE_CHECK", 0.1),
            patch("human_agent.adapters.peer_space.lan_mdns._interfaces", side_effect=lambda _selection: current),
        ):
            try:
                await wire.start(_card("fixture-roaming", uuid4().hex, "be"), lambda _card: None, receive)
                self.assertTrue(wire.connected())
                current = ()
                await _until(lambda: not wire.connected())
                current = interfaces
                await _until(wire.connected)
            finally:
                await wire.close()

    async def test_direct_client_stops_at_a_websocket_redirect(self) -> None:
        seen = []

        async def target(reader, writer):
            seen.append(True)
            writer.close()
            await writer.wait_closed()

        async def redirect(reader, writer):
            await reader.readuntil(b"\r\n\r\n")
            writer.write(
                f"HTTP/1.1 302 Found\r\nLocation: {location}\r\nContent-Length: 0\r\n"
                "Connection: close\r\n\r\n".encode()
            )
            await writer.drain()
            writer.close()
            await writer.wait_closed()

        destination = await asyncio.start_server(target, "127.0.0.1", 0)
        async with destination:
            location = f"ws://127.0.0.1:{destination.sockets[0].getsockname()[1]}/peer/v1"
            responder = await asyncio.start_server(redirect, "127.0.0.1", 0)
            async with responder:
                route = _Route("fixture", "fixture", "a" * 64, "127.0.0.1", "127.0.0.1",
                               responder.sockets[0].getsockname()[1])
                self.assertFalse(await LanMdnsWire(SimpleNamespace())._exchange(route))
            self.assertEqual(seen, [])
