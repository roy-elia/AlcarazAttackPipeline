"""Validate or render an operator-owned original analysis episode."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from services.original_analysis import (
    load_and_validate_manifest,
    render_original_analysis,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    validate = commands.add_parser("validate")
    validate.add_argument("manifest", type=Path)
    render = commands.add_parser("render")
    render.add_argument("manifest", type=Path)
    render.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "validate":
            manifest, _ = load_and_validate_manifest(args.manifest)
            result: object = {
                "episode_id": manifest.episode_id,
                "duration_seconds": manifest.duration_seconds,
                "valid": True,
            }
        else:
            result = render_original_analysis(
                args.manifest,
                args.output,
                project_dir=Path(__file__).resolve().parent / "watermark",
            )
    except (FileExistsError, OSError, RuntimeError, ValueError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1
    print(json.dumps({"ok": True, **result}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
