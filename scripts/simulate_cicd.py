#!/usr/bin/env python3
"""Walk the whole PR -> dev -> staging -> prod flow from one machine.

Useful before the GitHub side exists: it calls exactly the same deploy.py
commands the pipelines call, in the same order, with the same gates, so you
can watch the promotion happen in BigQuery.

  python scripts/simulate_cicd.py --branch feature/orders --pr-number 1 \
      --tag v0.1.0 --auto-approve
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

DEPLOY = [sys.executable, str(Path(__file__).resolve().parent / "deploy.py")]


def stage(title: str, args: list[str], auto_approve: bool) -> None:
    print("\n" + "=" * 72)
    print(title)
    print("=" * 72)
    print("+ " + " ".join(DEPLOY[1:] + args))
    if not auto_approve:
        answer = input("run this stage? [y/N] ").strip().lower()
        if answer != "y":
            print("skipped")
            return
    result = subprocess.run(DEPLOY + args)
    if result.returncode:
        sys.exit(f"stage failed: {title}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--branch", default="feature/demo", help="the PR source branch")
    ap.add_argument("--pr-number", default="1")
    ap.add_argument("--dev-branch", default="develop")
    ap.add_argument("--main-branch", default="main")
    ap.add_argument("--tag", default="v0.1.0")
    ap.add_argument("--auto-approve", action="store_true")
    ap.add_argument("--keep-sandbox", action="store_true")
    args = ap.parse_args()

    stage("STAGE 1/5  PR gate - compile only, no BigQuery writes",
          ["compile", "--env", "pr", "--commitish", args.branch,
           "--pr-number", args.pr_number], args.auto_approve)

    stage("STAGE 2/5  PR gate - build the change in an isolated pr sandbox",
          ["deploy", "--env", "pr", "--commitish", args.branch,
           "--pr-number", args.pr_number, "--wait"], args.auto_approve)

    if not args.keep_sandbox:
        stage("STAGE 2b    PR gate - drop the sandbox datasets",
              ["teardown", "--pr-number", args.pr_number], args.auto_approve)

    stage("STAGE 3/5  merge to develop - deploy dev",
          ["deploy", "--env", "dev", "--commitish", args.dev_branch, "--wait"],
          args.auto_approve)

    stage("STAGE 4/5  merge to main - deploy staging (full refresh)",
          ["deploy", "--env", "staging", "--commitish", args.main_branch,
           "--wait", "--full-refresh"], args.auto_approve)

    stage("STAGE 5/5  tag - release to prod (manual approval in real CI)",
          ["release", "--env", "prod", "--commitish", args.tag, "--wait"],
          args.auto_approve)

    print("\nPromotion complete. Scheduled prod runs: "
          "python scripts/deploy.py schedule --env prod")


if __name__ == "__main__":
    main()
