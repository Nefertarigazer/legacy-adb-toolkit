"""Structured errors used by adbkit."""

from __future__ import annotations

from typing import Optional


class AdbKitError(Exception):
    """Base error with a stable machine-readable kind and optional hint."""

    def __init__(self, kind: str, message: str, hint: Optional[str] = None):
        super().__init__(message)
        self.kind = kind
        self.message = message
        self.hint = hint

    def to_dict(self) -> dict:
        data = {"type": self.kind, "message": self.message}
        if self.hint:
            data["hint"] = self.hint
        return data


class UsageError(AdbKitError):
    def __init__(self, message: str, hint: Optional[str] = None):
        super().__init__("usage", message, hint)


class AdbNotFoundError(AdbKitError):
    def __init__(self, message: str, hint: Optional[str] = None):
        super().__init__("adb_not_found", message, hint)


class DeviceError(AdbKitError):
    def __init__(self, kind: str, message: str, hint: Optional[str] = None):
        super().__init__(kind, message, hint)


class TransferError(AdbKitError):
    def __init__(self, kind: str, message: str, hint: Optional[str] = None):
        super().__init__(kind, message, hint)


class InstallError(AdbKitError):
    def __init__(self, kind: str, message: str, hint: Optional[str] = None):
        super().__init__(kind, message, hint)
