"""Use the OS credential service directly, with no plaintext backend fallback."""

from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path

from human_agent.ports import CredentialStoreError

_SERVICE = "Human Agent Desktop"


class SystemKeyring:
    def __init__(self, data_path: Path) -> None:
        self._account = hashlib.sha256(os.fsencode(data_path)).hexdigest()

    @staticmethod
    def _backend():
        if sys.platform == "darwin":
            from keyring.backends.macOS import Keyring
            return Keyring()
        if sys.platform == "win32":
            from keyring.backends.Windows import WinVaultKeyring
            return WinVaultKeyring()
        if sys.platform == "linux":
            from keyring.backends.SecretService import Keyring
            return Keyring()
        raise CredentialStoreError("当前系统没有受支持的安全凭据库。")

    def get(self, name: str) -> str | None:
        try:
            return self._backend().get_password(_SERVICE, f"{self._account}:{name}")
        except Exception:
            raise CredentialStoreError("系统凭据库不可用。请解锁钥匙串或启动系统密钥服务。") from None

    def set(self, name: str, value: str | None) -> None:
        try:
            backend = self._backend()
            account = f"{self._account}:{name}"
            if value is not None:
                backend.set_password(_SERVICE, account, value)
            elif backend.get_password(_SERVICE, account) is not None:
                backend.delete_password(_SERVICE, account)
        except Exception:
            raise CredentialStoreError("系统未保存凭据。请确认已解锁钥匙串或系统密钥服务。") from None
