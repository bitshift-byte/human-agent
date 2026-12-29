"""Use the same pinned, read-only workspace boundary as artifact verification."""

from hashlib import sha256

from .verifier import AcceptanceVerifier


class FileObservationReader:
    def __init__(self, verifier: AcceptanceVerifier):
        self.verifier = verifier

    def snapshot(self, path, first, last):
        data = self.verifier.read_bytes(path)
        if not data or b"\x00" in data or len(data) > 262144:
            raise ValueError("请指定不超过 256 KB 的 UTF-8 文件。")
        lines = data.decode("utf-8-sig").splitlines()[first - 1:last]
        version = sha256(data).hexdigest()
        if not self.verifier.matches(path, version):
            raise ValueError("读取期间材料已变更。")
        return version, lines
