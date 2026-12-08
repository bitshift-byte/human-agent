from __future__ import annotations

import json
import os
import stat
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from human_agent.adapters.peer_space.identity_crypto import PeerIdentity, verify_card


_ROOM = "a" * 64
_OTHER_ROOM = "b" * 64


class TestPeerIdentityCrypto(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.alice_path = self.root / "alice" / "identity.key"
        self.alice = PeerIdentity.load(self.alice_path)
        self.bob = PeerIdentity.load(self.root / "bob.key")
        self.alice_card = self.alice.card(_ROOM, "协作方 A", "", ("engineering",))
        self.bob_card = self.bob.card(_ROOM, "协作方 B", "", ("testing",))
        self.verified_alice = verify_card(self.alice_card, _ROOM)
        self.verified_bob = verify_card(self.bob_card, _ROOM)

    def test_identity_is_stable_and_different_files_have_distinct_keys(self) -> None:
        reloaded = PeerIdentity.load(self.alice_path)
        self.assertEqual(reloaded.peer_id, self.alice.peer_id)
        self.assertNotEqual(reloaded.peer_id, self.bob.peer_id)
        self.assertRegex(reloaded.peer_id, r"^ha-[a-f0-9]{32}$")
        self.assertEqual(reloaded.card(_ROOM, "协作方 A", "", ("engineering",)), self.alice_card)

    def test_concurrent_first_loads_publish_a_single_identity(self) -> None:
        shared_path = self.root / "new.key"
        with ThreadPoolExecutor(max_workers=4) as pool:
            identities = list(pool.map(PeerIdentity.load, [shared_path] * 12))
        self.assertEqual(len({identity.peer_id for identity in identities}), 1)

    @unittest.skipIf(os.name == "nt", "POSIX ownership and mode checks")
    def test_identity_file_rejects_world_readable_existing_file(self) -> None:
        self.assertEqual(stat.S_IMODE(self.alice_path.stat().st_mode), 0o600)
        self.alice_path.chmod(0o644)
        with self.assertRaises((ValueError, PermissionError)):
            PeerIdentity.load(self.alice_path)

    @unittest.skipIf(os.name == "nt", "symlink creation requires Windows Developer Mode")
    def test_identity_file_never_follows_symlink(self) -> None:
        alias = self.root / "alias.key"
        alias.symlink_to(self.alice_path)
        with self.assertRaises((ValueError, OSError)):
            PeerIdentity.load(alias)

    def test_identity_load_does_not_rewrite_corrupt_file(self) -> None:
        self.alice_path.write_bytes(b"corrupt")
        with self.assertRaises(ValueError):
            PeerIdentity.load(self.alice_path)
        self.assertEqual(self.alice_path.read_bytes(), b"corrupt")

    def test_card_binds_room_profile_and_exchange_key_to_ed25519_identity(self) -> None:
        self.assertEqual(self.verified_alice.profile.peer_id, self.alice.peer_id)
        self.assertEqual(self.verified_alice.profile.name, "协作方 A")
        for card, room in (
            (self.alice_card, _OTHER_ROOM),
            ({**self.alice_card, "profile": {**self.alice_card["profile"], "peer_id": self.bob.peer_id}}, _ROOM),
            ({**self.alice_card, "exchange_key": self.bob_card["exchange_key"]}, _ROOM),
        ):
            with self.subTest(card=card, room=room), self.assertRaises(ValueError):
                verify_card(card, room)

    def test_directed_body_only_opens_with_intended_recipient_and_sender(self) -> None:
        message = {"instruction": "只分享这条已审批的工单", "deadline": 42.5}
        envelope = self.alice.seal(_ROOM, self.verified_bob, "request", "m-1", message)
        self.assertNotIn(message["instruction"], json.dumps(envelope, ensure_ascii=False))
        self.assertIsInstance(envelope["issued_at"], int)
        self.assertEqual(self.bob.open(envelope, _ROOM, self.verified_alice), message)
        with self.assertRaises(ValueError):
            self.alice.open(envelope, _ROOM, self.verified_alice)
        with self.assertRaises(ValueError):
            self.bob.open(envelope, _ROOM, self.verified_bob)

    def test_header_and_ciphertext_are_authenticated(self) -> None:
        envelope = self.alice.seal(_ROOM, self.verified_bob, "reply", "m-2", {"success": True})
        for field, value in (
            ("room", _OTHER_ROOM), ("id", "m-3"), ("kind", "ack"), ("issued_at", envelope["issued_at"] + 1),
            ("body", ("A" if envelope["body"][0] != "A" else "B") + envelope["body"][1:]),
        ):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.bob.open({**envelope, field: value}, _ROOM, self.verified_alice)

    def test_public_observation_exposes_only_a_controlled_receipt(self) -> None:
        payload = {"observation_id": "obs-1", "capability": "research"}
        observation = self.alice.seal(_ROOM, None, "observation", "m-4", payload)
        self.assertIsNone(observation["recipient"])
        self.assertNotIn("nonce", observation)
        self.assertEqual(observation["body"], payload)
        self.assertEqual(self.bob.open(observation, _ROOM, self.verified_alice), payload)
        with self.assertRaises(ValueError):
            self.alice.seal(_ROOM, None, "observation", "m-5", {**payload, "text": "private"})
        with self.assertRaises(ValueError):
            self.alice.seal(_ROOM, None, "observation", "m-6", {**payload, "capability": "not-supported"})
        with self.assertRaises(ValueError):
            self.alice.seal(_ROOM, None, "reply", "m-7", {"text": "private"})
        with self.assertRaises(ValueError):
            self.bob.open({**observation, "body": {**payload, "capability": "testing"}}, _ROOM, self.verified_alice)

    def test_directed_payload_rejects_oversize_or_non_json_data(self) -> None:
        for payload in ({"string": "a" * (32 * 1024)}, {"invalid_float": float("inf")}):
            with self.subTest(fields=payload.keys()), self.assertRaises(ValueError):
                self.alice.seal(_ROOM, self.verified_bob, "request", "m-8", payload)
