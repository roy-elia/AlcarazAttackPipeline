"""Read the Anthropic API key from the operating system's secret store.

The key is never read from ``.env`` or the environment, never placed on an
argv, and never written anywhere. It is read at call time and held in a
``SecretStr`` that is passed straight to the SDK client.

Only macOS is implemented. Any process running as this user can call
``/usr/bin/security`` and read the item; see docs/FIELD_NOTES.md for the real
backstops (a dedicated key, a Console spend limit, rotation).
"""

from __future__ import annotations

import os
import platform
import re
import subprocess
from pathlib import Path
from typing import Protocol

from pydantic import SecretStr

KEYCHAIN_SERVICE = "com.alcarazattack.anthropic-api-key"
KEYCHAIN_ACCOUNT = "pipeline"
SECURITY_BINARY = "/usr/bin/security"
# `security` exits 44 when the item does not exist.
_ITEM_NOT_FOUND = 44
_TIMEOUT_SECONDS = 15

# Credential variables the SDK would read on its own. ANTHROPIC_BASE_URL is
# not refused: the adapter pins the API host explicitly, so it has no effect.
FORBIDDEN_ENVIRONMENT_NAMES = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")

# Anthropic keys (sk-ant-api03-..., sk-ant-admin01-...). No leading word
# boundary, so a key glued to other text is still caught.
ANTHROPIC_KEY_PATTERN = re.compile(r"sk-ant-[A-Za-z0-9_-]{8,}")

SET_COMMAND = (
    f"{SECURITY_BINARY} add-generic-password -U -s {KEYCHAIN_SERVICE} "
    f"-a {KEYCHAIN_ACCOUNT} -w"
)


class KeyStoreUnavailable(RuntimeError):
    """The secret store cannot be used on this host."""


class AnthropicKeyMissing(RuntimeError):
    """No Anthropic API key is stored."""


class KeyBackend(Protocol):
    def read(self) -> SecretStr | None: ...

    def delete(self) -> bool: ...


class MacKeychainBackend:
    """Generic-password item in the login Keychain."""

    def __init__(self, security_binary: str = SECURITY_BINARY) -> None:
        self.security_binary = security_binary

    def read(self) -> SecretStr | None:
        result = self._run("find-generic-password", "-w")
        if result.returncode == _ITEM_NOT_FOUND:
            return None
        if result.returncode != 0:
            raise KeyStoreUnavailable(
                f"Keychain read failed with exit status {result.returncode}"
            )
        value = result.stdout.rstrip("\r\n")
        return SecretStr(value) if value else None

    def delete(self) -> bool:
        result = self._run("delete-generic-password")
        if result.returncode == _ITEM_NOT_FOUND:
            return False
        if result.returncode != 0:
            raise KeyStoreUnavailable(
                f"Keychain delete failed with exit status {result.returncode}"
            )
        return True

    def _run(self, command: str, *extra: str) -> subprocess.CompletedProcess[str]:
        if not Path(self.security_binary).is_file():
            raise KeyStoreUnavailable(f"{self.security_binary} is not available")
        # Shell-free, with a minimal environment. The key only ever arrives on
        # the captured stdout; stderr is discarded so no diagnostic can echo it.
        return subprocess.run(
            [
                self.security_binary,
                command,
                "-s",
                KEYCHAIN_SERVICE,
                "-a",
                KEYCHAIN_ACCOUNT,
                *extra,
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            check=False,
            shell=False,
            timeout=_TIMEOUT_SECONDS,
            env={"PATH": "/usr/bin:/bin", "HOME": os.environ.get("HOME", "")},
        )


class UnsupportedKeyBackend:
    """Placeholder for hosts without a designed secret store (Linux, the VM)."""

    def __init__(self, system: str) -> None:
        self.system = system

    def read(self) -> SecretStr | None:
        raise KeyStoreUnavailable(
            f"no Anthropic key store is designed for {self.system}; "
            "the Linux backend refuses until one is"
        )

    def delete(self) -> bool:
        return bool(self.read())


def redact_anthropic_keys(text: str) -> str:
    return ANTHROPIC_KEY_PATTERN.sub("[redacted-anthropic-key]", text)


def default_backend() -> KeyBackend:
    system = platform.system()
    if system == "Darwin":
        return MacKeychainBackend()
    return UnsupportedKeyBackend(system)


def read_api_key(backend: KeyBackend | None = None) -> SecretStr:
    """Return the stored key or raise; never consults the environment."""

    key = (backend or default_backend()).read()
    if key is None:
        raise AnthropicKeyMissing(
            "no Anthropic API key is stored; run manage_anthropic_key.py set"
        )
    return key


def key_suffix(key: SecretStr) -> str:
    value = key.get_secret_value()
    return value[-4:] if len(value) >= 8 else "????"


def forbidden_environment_names(environ: dict[str, str] | None = None) -> list[str]:
    """Names of credential variables present in the process environment."""

    source = os.environ if environ is None else environ
    return [name for name in FORBIDDEN_ENVIRONMENT_NAMES if name in source]


def env_file_names_forbidden_keys(env_file: Path) -> list[str]:
    """Names of credential variables assigned in an env file.

    Only variable names are inspected; values are never kept or returned.
    """

    try:
        lines = env_file.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    found: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("export "):
            stripped = stripped[len("export ") :].lstrip()
        name = stripped.split("=", 1)[0].strip() if "=" in stripped else ""
        if name in FORBIDDEN_ENVIRONMENT_NAMES and name not in found:
            found.append(name)
    return found
