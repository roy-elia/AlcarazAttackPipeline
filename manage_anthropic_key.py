"""Check, store, or remove the pipeline's Anthropic API key in the Keychain.

    .venv/bin/python manage_anthropic_key.py status   # present/absent, last 4 only
    .venv/bin/python manage_anthropic_key.py set      # prints the command to run yourself
    .venv/bin/python manage_anthropic_key.py delete

``set`` never takes the key. It prints the ``security`` command for the
operator to run in their own terminal; with ``-w`` last and no value,
``security`` prompts for the key, so it never enters argv or shell history.
"""

from __future__ import annotations

import argparse
import json
import sys

from services.anthropic_key import (
    KEYCHAIN_ACCOUNT,
    KEYCHAIN_SERVICE,
    SET_COMMAND,
    KeyBackend,
    KeyStoreUnavailable,
    default_backend,
    key_suffix,
)


def run(command: str, backend: KeyBackend | None = None) -> tuple[int, dict[str, object]]:
    if command == "set":
        return 0, {
            "run_this_yourself": SET_COMMAND,
            "note": (
                "security prompts for the key twice. Use a dedicated key from a "
                "workspace with a monthly spend limit at or below $100. Never "
                "paste the key into chat, a prompt, a file, or .env."
            ),
        }
    store = backend or default_backend()
    try:
        if command == "status":
            key = store.read()
            payload: dict[str, object] = {
                "service": KEYCHAIN_SERVICE,
                "account": KEYCHAIN_ACCOUNT,
                "present": key is not None,
            }
            if key is not None:
                payload["last4"] = key_suffix(key)
            return 0, payload
        if command == "delete":
            return 0, {"deleted": store.delete()}
    except KeyStoreUnavailable as exc:
        return 1, {"error": str(exc)}
    raise ValueError(f"unknown command {command!r}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=["status", "set", "delete"])
    args = parser.parse_args(argv)
    code, payload = run(args.command)
    print(json.dumps(payload, indent=2))
    return code


if __name__ == "__main__":
    sys.exit(main())
