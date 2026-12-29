"""Signed peer identities and end-to-end authenticated collaboration envelopes."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import stat
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature, InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from human_agent.contracts import PEER_CAPABILITIES, PeerProfile

from .settings import valid_id, valid_text


_CARD_TAG = b"Human Agent peer card v1\x00"
_WIRE_TAG = b"Human Agent peer envelope v1\x00"
_KEY_TAG = b"Human Agent X25519 key v1\x00"
_FILE_TAG = b"HA-PEER-IDENTITY-1\x00"
_MAX_KEY_FILE = 8192
_MAX_PAYLOAD = 32 * 1024
_HEX_LOWER = frozenset("0123456789abcdef")
_B64URL_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")
_DIRECT_KINDS = ("request", "reply", "ack")
_CARD_FIELDS = {"v", "room", "profile", "signing_key", "exchange_key", "signature"}
_HEADER_FIELDS = ("v", "room", "sender", "recipient", "kind", "id", "issued_at")
_WIRE_FIELDS = {*_HEADER_FIELDS, "body", "signature"}


def _json_bytes(value: object) -> bytes:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValueError("协作载荷需使用有效的 JSON。") from exc


def _encoded(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _decoded(value: object, maximum: int, *, exact: bool = True) -> bytes:
    max_length = (4 * maximum + 2) // 3
    if not isinstance(value, str) or not value or len(value) > max_length or not all(ch in _B64URL_CHARS for ch in value):
        raise ValueError("协作密文的编码无效。")
    try:
        padding = "=" * (-len(value) % 4)
        decoded = base64.b64decode(value + padding, altchars=b"-_", validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("协作密文的编码无效。") from None
    length = len(decoded)
    if length > maximum or (exact and length != maximum) or _encoded(decoded) != value:
        raise ValueError("协作密文的长度或编码无效。")
    return decoded


def _check_room(room: object) -> None:
    if not isinstance(room, str) or len(room) != 64 or not all(ch in _HEX_LOWER for ch in room):
        raise ValueError("协作房间标识无效。")


def _peer_id(public_key: bytes) -> str:
    return "ha-" + hashlib.sha256(public_key).hexdigest()[:32]


def _verify_signature(public_key: Ed25519PublicKey, signature: object, message: bytes) -> None:
    try:
        public_key.verify(_decoded(signature, 64), message)
    except InvalidSignature:
        raise ValueError("协作签名无效。") from None


def _is_capability(value: object) -> bool:
    return isinstance(value, str) and value in PEER_CAPABILITIES


def _check_profile(raw: object, peer_id: str) -> PeerProfile:
    if not isinstance(raw, dict) or raw.keys() != {"peer_id", "name", "title", "capabilities"}:
        raise ValueError("协作名片字段无效。")
    name, title, capabilities = raw["name"], raw["title"], raw["capabilities"]
    if (
        raw["peer_id"] != peer_id or not valid_text(name, 192) or not name.strip()
        or not valid_text(title, 192) or not isinstance(capabilities, list)
        or len(capabilities) > len(PEER_CAPABILITIES) or not all(map(_is_capability, capabilities))
        or len(set(capabilities)) != len(capabilities)
    ):
        raise ValueError("协作名片内容无效。")
    return PeerProfile(peer_id, name, title, tuple(capabilities))


def _check_observation(payload: object) -> None:
    if (
        not isinstance(payload, dict) or payload.keys() != {"observation_id", "capability"}
        or not valid_id(payload["observation_id"], 128) or not _is_capability(payload["capability"])
    ):
        raise ValueError("公开协作事件只能包含受控类别与回执编号。")


def _check_key_file(info: os.stat_result) -> None:
    reparse = getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    if not stat.S_ISREG(info.st_mode) or reparse:
        raise PermissionError("协作身份文件必须是普通文件。")
    if os.name == "posix" and (info.st_uid != os.geteuid() or info.st_mode & 0o077):
        raise PermissionError("协作身份文件需要属于当前用户，权限应为 0600。")


def _read_key_file(path: Path) -> bytes:
    original = path.lstat()
    _check_key_file(original)
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as handle:
        actual = os.fstat(handle.fileno())
        _check_key_file(actual)
        if not os.path.samestat(original, actual):
            raise PermissionError("协作身份文件在读取过程中发生变化。")
        return handle.read(_MAX_KEY_FILE + 1)


def _windows_protect(data: bytes, *, decrypt: bool = False) -> bytes:
    """Use Windows user-scoped DPAPI for keys stored on NTFS."""
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("length", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]

    buffer = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    source = Blob(len(buffer), buffer)
    output = Blob()
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    operation = crypt32.CryptUnprotectData if decrypt else crypt32.CryptProtectData
    description = ctypes.POINTER(wintypes.LPWSTR) if decrypt else wintypes.LPCWSTR
    operation.argtypes = [
        ctypes.POINTER(Blob), description, ctypes.POINTER(Blob), wintypes.LPVOID,
        wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(Blob),
    ]
    operation.restype = wintypes.BOOL
    if not operation(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(output)):
        raise ValueError("Windows 无法读取或保护当前用户的协作身份密钥。")
    free = ctypes.WinDLL("kernel32", use_last_error=True).LocalFree
    free.argtypes = [wintypes.LPVOID]
    free.restype = wintypes.LPVOID
    try:
        if output.length > _MAX_KEY_FILE:
            raise ValueError("Windows 协作身份数据超出大小限制。")
        return ctypes.string_at(output.data, output.length)
    finally:
        free(output.data)


def _publish_key_file(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor, temporary_name = tempfile.mkstemp(prefix=".peer-identity-", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            if os.name == "nt":
                # On Windows rename fails atomically when the destination exists.
                temporary.rename(path)
            else:
                os.link(temporary, path)
        except FileExistsError:
            # A concurrent process published its fully written identity first.
            pass
    finally:
        temporary.unlink(missing_ok=True)


@dataclass(frozen=True, slots=True)
class VerifiedPeer:
    profile: PeerProfile
    room: str
    signing_key: Ed25519PublicKey = field(repr=False)
    exchange_key: X25519PublicKey = field(repr=False)


def verify_card(raw: dict[str, Any], room: str) -> VerifiedPeer:
    _check_room(room)
    if (
        not isinstance(raw, dict) or raw.keys() != _CARD_FIELDS
        or type(raw["v"]) is not int or raw["v"] != 1 or raw["room"] != room
    ):
        raise ValueError("协作名片版本或房间不匹配。")
    signing_bytes = _decoded(raw["signing_key"], 32)
    exchange_bytes = _decoded(raw["exchange_key"], 32)
    profile = _check_profile(raw["profile"], _peer_id(signing_bytes))
    signing_key = Ed25519PublicKey.from_public_bytes(signing_bytes)
    card_body = {key: value for key, value in raw.items() if key != "signature"}
    _verify_signature(signing_key, raw["signature"], _CARD_TAG + _json_bytes(card_body))
    return VerifiedPeer(profile, room, signing_key, X25519PublicKey.from_public_bytes(exchange_bytes))


@dataclass(frozen=True, slots=True)
class PeerIdentity:
    _signing: Ed25519PrivateKey = field(repr=False)
    _exchange: X25519PrivateKey = field(repr=False)

    @classmethod
    def load(cls, path: Path) -> PeerIdentity:
        try:
            data = _read_key_file(path)
        except FileNotFoundError:
            generated = cls(Ed25519PrivateKey.generate(), X25519PrivateKey.generate())
            plain = generated._signing.private_bytes_raw() + generated._exchange.private_bytes_raw()
            protected = _windows_protect(plain) if os.name == "nt" else plain
            _publish_key_file(path, _FILE_TAG + protected)
            data = _read_key_file(path)
        if len(data) > _MAX_KEY_FILE or not data.startswith(_FILE_TAG):
            raise ValueError("协作身份文件格式无效。")
        raw = data[len(_FILE_TAG):]
        if os.name == "nt":
            raw = _windows_protect(raw, decrypt=True)
        if len(raw) != 64:
            raise ValueError("协作身份密钥长度无效。")
        return cls(Ed25519PrivateKey.from_private_bytes(raw[:32]), X25519PrivateKey.from_private_bytes(raw[32:]))

    @property
    def peer_id(self) -> str:
        return _peer_id(self._signing.public_key().public_bytes_raw())

    def card(self, room: str, name: str, title: str, capabilities: tuple[str, ...]) -> dict[str, Any]:
        _check_room(room)
        profile = {"peer_id": self.peer_id, "name": name, "title": title, "capabilities": list(capabilities)}
        _check_profile(profile, self.peer_id)
        body = {
            "v": 1, "room": room, "profile": profile,
            "signing_key": _encoded(self._signing.public_key().public_bytes_raw()),
            "exchange_key": _encoded(self._exchange.public_key().public_bytes_raw()),
        }
        signature = self._signing.sign(_CARD_TAG + _json_bytes(body))
        return {**body, "signature": _encoded(signature)}

    def _cipher(self, room: str, peer: VerifiedPeer, sender: str, recipient: str) -> ChaCha20Poly1305:
        if peer.room != room:
            raise ValueError("目标协作身份不属于当前房间。")
        shared = self._exchange.exchange(peer.exchange_key)
        context = _KEY_TAG + sender.encode("ascii") + b"\x00" + recipient.encode("ascii")
        key = HKDF(algorithm=hashes.SHA256(), length=32, salt=bytes.fromhex(room), info=context).derive(shared)
        return ChaCha20Poly1305(key)

    def seal(
        self, room: str, recipient: VerifiedPeer | None, kind: str, message_id: str, payload: dict[str, Any],
    ) -> dict[str, Any]:
        _check_room(room)
        if not valid_id(message_id, 128) or not isinstance(payload, dict):
            raise ValueError("协作消息编号或正文无效。")
        sender = self.peer_id
        target = recipient.profile.peer_id if recipient is not None else None
        header = {
            "v": 1, "room": room, "sender": sender, "recipient": target,
            "kind": kind, "id": message_id, "issued_at": int(time.time()),
        }
        if kind == "observation" and target is None:
            _check_observation(payload)
            envelope = {**header, "body": dict(payload)}
        elif kind in _DIRECT_KINDS and recipient is not None and target != sender:
            data = _json_bytes(payload)
            if len(data) > _MAX_PAYLOAD:
                raise ValueError("协作工单超出大小限制。")
            nonce = os.urandom(12)
            cipher = self._cipher(room, recipient, sender, target)
            encrypted = cipher.encrypt(nonce, data, _WIRE_TAG + _json_bytes(header))
            envelope = {**header, "nonce": _encoded(nonce), "body": _encoded(encrypted)}
        else:
            raise ValueError("协作消息类型与接收方不匹配。")
        signature = self._signing.sign(_WIRE_TAG + _json_bytes(envelope))
        return {**envelope, "signature": _encoded(signature)}

    def open(self, raw: dict[str, Any], room: str, sender: VerifiedPeer) -> dict[str, Any]:
        _check_room(room)
        if not isinstance(raw, dict):
            raise ValueError("协作消息格式无效。")
        kind = raw.get("kind")
        public = kind == "observation"
        required = _WIRE_FIELDS if public else _WIRE_FIELDS | {"nonce"}
        target = None if public else self.peer_id
        if (
            raw.keys() != required or type(raw["v"]) is not int or raw["v"] != 1
            or raw["room"] != room or sender.room != room or raw["sender"] != sender.profile.peer_id
            or raw["recipient"] != target or not valid_id(raw["id"], 128)
            or type(raw["issued_at"]) is not int or not 0 <= raw["issued_at"] < (1 << 53)
            or (not public and kind not in _DIRECT_KINDS)
        ):
            raise ValueError("协作消息头无效。")
        if public:
            _check_observation(raw["body"])
        else:
            nonce = _decoded(raw["nonce"], 12)
            encrypted = _decoded(raw["body"], _MAX_PAYLOAD + 16, exact=False)
            if len(encrypted) < 16:
                raise ValueError("协作密文长度无效。")
        signed = {key: value for key, value in raw.items() if key != "signature"}
        _verify_signature(sender.signing_key, raw["signature"], _WIRE_TAG + _json_bytes(signed))
        if public:
            return dict(raw["body"])

        header = {key: raw[key] for key in _HEADER_FIELDS}
        cipher = self._cipher(room, sender, sender.profile.peer_id, self.peer_id)
        try:
            data = cipher.decrypt(nonce, encrypted, _WIRE_TAG + _json_bytes(header))
            payload = json.loads(data)
            if not isinstance(payload, dict) or _json_bytes(payload) != data:
                raise ValueError("协作消息正文格式无效。")
        except (InvalidTag, ValueError, RecursionError):
            raise ValueError("协作消息正文无法验证。") from None
        return payload
