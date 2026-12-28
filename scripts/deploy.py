#!/usr/bin/env python3
"""One entry point for every environment promotion in this repo.

The same command runs on a laptop and inside CI; only the arguments change.

  python scripts/deploy.py compile  --env dev  --commitish develop
  python scripts/deploy.py deploy   --env pr   --commitish feature/x --pr-number 42 --wait
  python scripts/deploy.py deploy   --env dev  --commitish develop --wait
  python scripts/deploy.py deploy   --env staging --commitish main --wait
  python scripts/deploy.py release  --env prod --commitish v1.4.0
  python scripts/deploy.py schedule --env prod
  python scripts/deploy.py teardown --pr-number 42

Connection settings come from the environment (CI sets them as repo variables):
  DATAFORM_PROJECT     GCP project that hosts the Dataform repository
  DATAFORM_LOCATION    e.g. us-central1
  DATAFORM_REPOSITORY  Dataform repository id
  DATAFORM_SERVICE_ACCOUNT  optional - run BigQuery jobs as this SA
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict

sys.path.insert(0, str(Path(__file__).resolve().parent))
from dataform_api import DataformClient, DataformApiError  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]
ENV_DIR = REPO_ROOT / "environments"


def exe(name: str) -> str:
    """Resolve a CLI name to a full path before handing it to subprocess.

    On Windows `gcloud` and `bq` are .cmd shims; Python's subprocess cannot
    launch them from a bare name and raises WinError 2. shutil.which() honours
    PATHEXT, so it returns the real gcloud.cmd path.
    """
    found = shutil.which(name)
    if not found:
        sys.exit(
            f"'{name}' was not found on PATH. Install the Google Cloud CLI and "
            f"reopen your shell so PATH is refreshed."
        )
    return found


def load_env(env: str) -> Dict[str, Any]:
    path = ENV_DIR / f"{env}.json"
    if not path.exists():
        sys.exit(f"No environment file: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def client() -> DataformClient:
    try:
        return DataformClient(
            project=os.environ["DATAFORM_PROJECT"],
            location=os.environ["DATAFORM_LOCATION"],
            repository=os.environ["DATAFORM_REPOSITORY"],
        )
    except KeyError as missing:
        sys.exit(f"Environment variable {missing} is not set")


def compilation_config(cfg: Dict[str, Any], pr_number: str | None) -> Dict[str, Any]:
    code_cfg = dict(cfg["codeCompilationConfig"])
    if pr_number:
        code_cfg["schemaSuffix"] = f"pr{pr_number}"
        code_cfg["vars"] = dict(code_cfg.get("vars", {}))
        code_cfg["vars"]["env"] = f"pr{pr_number}"
        # Do not touch landing_dataset: schemaSuffix is already applied to every
        # non-declaration target, so poc_landing becomes poc_landing_pr<N>.
    return code_cfg


def do_compile(args: argparse.Namespace) -> None:
    cfg = load_env(args.env)
    api = client()
    code_cfg = compilation_config(cfg, args.pr_number)
    result = api.create_compilation_result(args.commitish, code_cfg)
    actions = api.query_compilation_actions(result["name"])
    print(f"Compiled {args.commitish} for '{args.env}': {len(actions)} actions")
    for action in actions:
        target = action.get("target", {})
        print(
            "  {schema}.{name}".format(
                schema=target.get("schema", "?"), name=target.get("name", "?")
            )
        )
    print(f"compilationResult={result['name']}")
    if args.output:
        Path(args.output).write_text(result["name"], encoding="utf-8")


def do_deploy(args: argparse.Namespace) -> None:
    cfg = load_env(args.env)
    api = client()
    code_cfg = compilation_config(cfg, args.pr_number)
    result = api.create_compilation_result(args.commitish, code_cfg)
    print(f"compilationResult={result['name']}")

    inv_cfg = cfg.get("invocation", {})
    invocation = api.invoke(
        compilation_result=result["name"],
        included_tags=args.tags or inv_cfg.get("includedTags"),
        full_refresh=args.full_refresh or bool(inv_cfg.get("fullRefresh")),
        transitive_dependencies=bool(
            inv_cfg.get("transitiveDependenciesIncluded", True)
        ),
        service_account=os.environ.get("DATAFORM_SERVICE_ACCOUNT"),
    )
    name = invocation["name"]
    print(f"workflowInvocation={name}")
    if not args.wait:
        return

    final = api.wait_for(name, poll_seconds=args.poll_seconds)
    state = final.get("state")
    print(f"state={state}")
    if state != "SUCCEEDED":
        for action in api.failed_actions(name):
            target = action.get("target", {})
            print(
                "FAILED {schema}.{name}: {msg}".format(
                    schema=target.get("schema", "?"),
                    name=target.get("name", "?"),
                    msg=(action.get("failureReason") or "")[:500],
                )
            )
        sys.exit(1)


def do_release(args: argparse.Namespace) -> None:
    """Point a release config at a commit and run it - the production path."""
    cfg = load_env(args.env)
    api = client()
    release_id = cfg.get("releaseConfigId") or args.env
    api.upsert_release_config(
        release_config_id=release_id,
        git_commitish=args.commitish,
        code_compilation_config=cfg["codeCompilationConfig"],
    )
    print(f"releaseConfig '{release_id}' now tracks {args.commitish}")
    if args.no_run:
        return
    args.pr_number = None
    do_deploy(args)


def do_schedule(args: argparse.Namespace) -> None:
    cfg = load_env(args.env)
    cron = cfg.get("cronSchedule")
    if not cron:
        sys.exit(f"environments/{args.env}.json has no cronSchedule")
    api = client()
    release_id = cfg.get("releaseConfigId") or args.env
    api.upsert_workflow_config(
        workflow_config_id=f"{args.env}-daily",
        release_config_id=release_id,
        cron_schedule=cron,
        time_zone=cfg.get("timeZone", "UTC"),
        service_account=os.environ.get("DATAFORM_SERVICE_ACCOUNT"),
    )
    print(f"workflowConfig '{args.env}-daily' scheduled: {cron} ({cfg.get('timeZone', 'UTC')})")


def sandbox_datasets(pr_number: str) -> list[str]:
    """Dataset names a PR sandbox creates, derived from environments/pr.json."""
    code_cfg = load_env("pr")["codeCompilationConfig"]
    bases = {
        code_cfg.get("defaultSchema", "poc_biz"),
        code_cfg.get("assertionSchema", "poc_assertions"),
        code_cfg.get("vars", {}).get("landing_dataset", "poc_landing"),
    }
    return sorted(f"{base}_pr{pr_number}" for base in bases)


def do_teardown(args: argparse.Namespace) -> None:
    """Drop the ephemeral datasets a PR sandbox created."""
    project = os.environ.get("DATAFORM_PROJECT")
    if not project:
        sys.exit("Environment variable 'DATAFORM_PROJECT' is not set")
    failures = []
    for dataset in sandbox_datasets(args.pr_number):
        cmd = ["bq", "--project_id", project, "rm", "-r", "-f", "-d",
               f"{project}:{dataset}"]
        print("+", " ".join(cmd))
        if subprocess.run([exe(cmd[0]), *cmd[1:]], check=False).returncode:
            failures.append(dataset)
    if failures:
        # A sandbox that was never built has nothing to drop - warn, do not fail
        # the pipeline, or every PR that only touched docs would go red.
        print(f"warning: could not drop {', '.join(failures)} (may not exist)")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Dataform environment promotion")
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--env", required=True, choices=["pr", "dev", "staging", "prod"])
        p.add_argument("--commitish", required=True, help="branch, tag or commit SHA")
        p.add_argument("--pr-number", default=None)

    c = sub.add_parser("compile", help="compile only - no BigQuery writes")
    common(c)
    c.add_argument("--output", default=None, help="write the compilationResult name here")
    c.set_defaults(func=do_compile)

    d = sub.add_parser("deploy", help="compile then run in BigQuery")
    common(d)
    d.add_argument("--wait", action="store_true")
    d.add_argument("--poll-seconds", type=int, default=15)
    d.add_argument("--full-refresh", action="store_true")
    d.add_argument("--tags", nargs="*", default=None)
    d.set_defaults(func=do_deploy)

    r = sub.add_parser("release", help="update a release config, then run it")
    common(r)
    r.add_argument("--wait", action="store_true")
    r.add_argument("--poll-seconds", type=int, default=15)
    r.add_argument("--full-refresh", action="store_true")
    r.add_argument("--tags", nargs="*", default=None)
    r.add_argument("--no-run", action="store_true")
    r.set_defaults(func=do_release)

    s = sub.add_parser("schedule", help="create/update the scheduled workflow config")
    s.add_argument("--env", required=True, choices=["dev", "staging", "prod"])
    s.set_defaults(func=do_schedule)

    t = sub.add_parser("teardown", help="drop a PR sandbox's datasets")
    t.add_argument("--pr-number", required=True)
    t.set_defaults(func=do_teardown)

    return parser


def main() -> None:
    args = build_parser().parse_args()
    try:
        args.func(args)
    except DataformApiError as exc:
        sys.exit(str(exc))


if __name__ == "__main__":
    main()
