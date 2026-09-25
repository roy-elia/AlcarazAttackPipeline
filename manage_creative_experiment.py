"""Preregister, approve, run, and inspect governed creative experiments."""

from __future__ import annotations

import argparse
import json

from services.creative_experiments import CreativeExperimentStore, ExperimentRegistration


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    register = commands.add_parser("register")
    register.add_argument("experiment_id")
    register.add_argument("--hypothesis", required=True)
    register.add_argument("--primary-metric", required=True)
    register.add_argument("--minimum-posts-per-variant", type=int, required=True)
    register.add_argument("--guardrail-metric", required=True)
    register.add_argument("--guardrail-threshold", type=float, required=True)
    register.add_argument("--stop-rule", required=True)
    approve = commands.add_parser("approve")
    approve.add_argument("experiment_id")
    approve.add_argument("--approved-by", required=True)
    transition = commands.add_parser("transition")
    transition.add_argument("experiment_id")
    transition.add_argument("--status", choices=("running", "stopped", "completed"), required=True)
    status = commands.add_parser("status")
    status.add_argument("experiment_id", nargs="?")
    args = parser.parse_args(argv)
    store = CreativeExperimentStore()
    try:
        if args.command == "register":
            result: object = store.preregister(
                ExperimentRegistration(
                    experiment_id=args.experiment_id,
                    hypothesis=args.hypothesis,
                    primary_metric=args.primary_metric,
                    minimum_posts_per_variant=args.minimum_posts_per_variant,
                    guardrail_metric=args.guardrail_metric,
                    guardrail_threshold=args.guardrail_threshold,
                    stop_rule=args.stop_rule,
                )
            ).model_dump(mode="json")
        elif args.command == "approve":
            store.approve(args.experiment_id, approved_by=args.approved_by)
            result = store.summary(experiment_id=args.experiment_id)
        elif args.command == "transition":
            store.transition(args.experiment_id, status=args.status)
            result = store.summary(experiment_id=args.experiment_id)
        else:
            result = store.summary(experiment_id=args.experiment_id)
    except (OSError, ValueError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1
    print(json.dumps({"ok": True, "result": result}, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
