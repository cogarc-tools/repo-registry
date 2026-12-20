"""CLI for local preview and workflow-owned application."""
import argparse
from dataclasses import asdict
import json
import os
from pathlib import Path

from .config import ConfigError, registry, select
from .engine import preview, reconcile
from .github import ApiError, GitHub


def emit(value):
    print(json.dumps(value, indent=2, ensure_ascii=True, sort_keys=True))


def main(argv=None):
    parser = argparse.ArgumentParser(prog="repo-registry")
    parser.add_argument("--root", type=Path, default=Path.cwd())
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("validate")
    plan = sub.add_parser("plan")
    plan.add_argument("--project-file", action="append")
    apply = sub.add_parser("apply")
    apply.add_argument("--project-file", action="append", required=True)
    apply.add_argument("--allow-name", action="append", required=True)
    args = parser.parse_args(argv)
    try:
        org, declarations = registry(args.root)
        selected = select(declarations, getattr(args, "project_file", None))
        if args.command == "validate":
            emit({"status": "valid", "projects": len(declarations), "repositories": len(selected)})
            return 0
        if args.command == "plan":
            emit(preview(org.name, selected))
            return 0
        if (os.environ.get("GITHUB_ACTIONS") != "true"
                or os.environ.get("COGARC_ENABLE_LIVE") != "1"
                or os.environ.get("GITHUB_REPOSITORY") != "cogarc-tools/repo-registry"):
            raise ConfigError("live_apply_disabled_or_wrong_context")
        names = set(args.allow_name)
        if len(names) != len(args.allow_name) or not names <= {entry.name for entry in selected}:
            raise ConfigError("allow-list must contain unique names from selected projects")
        selected = [entry for entry in selected if entry.name in names]
        api = GitHub(os.environ.get("GH_TOKEN", ""))
        outcomes = reconcile(api, org.name, selected)
        skipped = [entry.name for entry in selected[len(outcomes):]]
        report = [{key: value for key, value in asdict(row).items()
                   if key != "repository_id" or row.visibility != "private"} for row in outcomes]
        emit({"organization": org.name, "outcomes": report,
              "unattempted": skipped})
        return 1 if skipped or any(row.status in {"failed", "needs_review"} for row in outcomes) else 0
    except (ConfigError, ApiError, OSError) as exc:
        emit({"status": "failed", "reason": str(exc) if not isinstance(exc, OSError) else "local_io_error"})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
