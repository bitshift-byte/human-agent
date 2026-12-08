"""OS credentials and desktop runtime configuration adapters."""

from .desktop_settings import RuntimeSettingsStore
from .system_keyring import SystemKeyring

__all__ = ["RuntimeSettingsStore", "SystemKeyring"]
