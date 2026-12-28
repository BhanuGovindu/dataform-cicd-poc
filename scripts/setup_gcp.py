#!/usr/bin/env python3
"""One-time GCP setup for the Dataform CI/CD PoC.

Written in Python (not PowerShell) so it runs unchanged on a machine whose
execution policy blocks unsigned .ps1 scripts. Every step is a `gcloud`/`bq`
call, printed before it runs; use --dry-run to see the plan first.

  python scripts/setup_gcp.py --project dataform-cicd-poc \
      --location us-central1 --github-repo bhanu/dataform-cicd-poc --dry-run

Steps
  1  enable the APIs Dataform, BigQuery, Secret Manager and IAM need
  2  create the BigQuery datasets for raw / landing / biz / assertions
  3  create the execution service account and grant it BigQuery rights
  4  create the Dataform service agent and let it impersonate that account
  5  create a Workload Identity Federation pool + GitHub provider (keyless CI)
  6  create the CI service account and bind it to the GitHub repository
  7  print the Dataform repository + Git remote commands to finish by hand
"""

from __future__ import annotations

import argparse
import shlex
import shutil
import subprocess
import sys

DATASETS = ["poc_raw", "poc_landing", "poc_biz", "poc_assertions"]
ENV_SUFFIXES = ["dev", "stg", "prd"]
APIS = [
    "dataform.googleapis.com",
    "bigquery.googleapis.com",
    "secretmanager.googleapis.com",
    "iam.googleapis.com",
    "iamcredentials.googleapis.com",
    "sts.googleapis.com",
    "cloudbuild.googleapis.com",
]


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


def run(cmd: list[str], dry_run: bool, allow_fail: bool = True) -> None:
    print("+ " + " ".join(shlex.quote(c) for c in cmd))
    if dry_run:
        return
    result = subprocess.run([exe(cmd[0]), *cmd[1:]])
    if result.returncode and not allow_fail:
        sys.exit(f"command failed with exit code {result.returncode}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", required=True)
    ap.add_argument("--project-number", default=None,
                    help="numeric project number; read from gcloud when omitted")
    ap.add_argument("--location", default="us-central1")
    ap.add_argument("--github-repo", required=True, help="owner/repo on GitHub")
    ap.add_argument("--pool-id", default="github-pool")
    ap.add_argument("--provider-id", default="github-provider")
    ap.add_argument("--ci-sa", default="dataform-ci")
    ap.add_argument("--exec-sa", default="dataform-exec")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    project = args.project
    number = args.project_number
    if not number and not args.dry_run:
        number = subprocess.check_output(
            [exe("gcloud"), "projects", "describe", project,
             "--format=value(projectNumber)"],
            text=True,
        ).strip()
    number = number or "PROJECT_NUMBER"

    ci_sa = f"{args.ci_sa}@{project}.iam.gserviceaccount.com"
    exec_sa = f"{args.exec_sa}@{project}.iam.gserviceaccount.com"
    dataform_agent = f"service-{number}@gcp-sa-dataform.iam.gserviceaccount.com"

    print("\n=== 1. enable APIs ===")
    run(["gcloud", "services", "enable", *APIS, f"--project={project}"], args.dry_run)

    print("\n=== 2. BigQuery datasets (one set per environment suffix) ===")
    for dataset in DATASETS:
        for suffix in ENV_SUFFIXES:
            # poc_raw holds the shared source data and is not suffixed.
            name = dataset if dataset == "poc_raw" else f"{dataset}_{suffix}"
            run(["bq", "--project_id", project, "--location", args.location,
                 "mk", "--dataset", f"{project}:{name}"], args.dry_run)
            if dataset == "poc_raw":
                break

    print("\n=== 3. execution service account ===")
    run(["gcloud", "iam", "service-accounts", "create", args.exec_sa,
         f"--project={project}", "--display-name=Dataform BigQuery execution"],
        args.dry_run)
    for role in ["roles/bigquery.jobUser", "roles/bigquery.dataEditor"]:
        run(["gcloud", "projects", "add-iam-policy-binding", project,
             f"--member=serviceAccount:{exec_sa}", f"--role={role}"], args.dry_run)

    print("\n=== 4. create the Dataform service agent, then let it act as the "
          "execution SA ===")
    # Enabling an API does not create its service agent - the agent appears
    # lazily on first use, and you cannot grant a role to an account that does
    # not exist yet. Asking for the identity up front creates it immediately.
    # Needs the gcloud beta component (gcloud components install beta).
    run(["gcloud", "beta", "services", "identity", "create",
         "--service=dataform.googleapis.com", f"--project={project}"],
        args.dry_run)
    run(["gcloud", "iam", "service-accounts", "add-iam-policy-binding", exec_sa,
         f"--project={project}", f"--member=serviceAccount:{dataform_agent}",
         "--role=roles/iam.serviceAccountTokenCreator"], args.dry_run)

    print("\n=== 5. Workload Identity Federation pool + GitHub provider ===")
    run(["gcloud", "iam", "workload-identity-pools", "create", args.pool_id,
         f"--project={project}", "--location=global",
         "--display-name=GitHub Actions pool"], args.dry_run)
    owner = args.github_repo.split("/")[0]
    run(["gcloud", "iam", "workload-identity-pools", "providers", "create-oidc",
         args.provider_id, f"--project={project}", "--location=global",
         f"--workload-identity-pool={args.pool_id}",
         "--display-name=GitHub provider",
         "--attribute-mapping=google.subject=assertion.sub,"
         "attribute.repository=assertion.repository,"
         "attribute.ref=assertion.ref",
         f"--attribute-condition=assertion.repository_owner=='{owner}'",
         "--issuer-uri=https://token.actions.githubusercontent.com"], args.dry_run)

    print("\n=== 6. CI service account bound to the GitHub repository ===")
    run(["gcloud", "iam", "service-accounts", "create", args.ci_sa,
         f"--project={project}", "--display-name=Dataform CI"], args.dry_run)
    for role in ["roles/dataform.editor", "roles/bigquery.jobUser"]:
        run(["gcloud", "projects", "add-iam-policy-binding", project,
             f"--member=serviceAccount:{ci_sa}", f"--role={role}"], args.dry_run)
    run(["gcloud", "iam", "service-accounts", "add-iam-policy-binding", ci_sa,
         f"--project={project}", "--role=roles/iam.workloadIdentityUser",
         f"--member=principalSet://iam.googleapis.com/projects/{number}"
         f"/locations/global/workloadIdentityPools/{args.pool_id}"
         f"/attribute.repository/{args.github_repo}"], args.dry_run)
    run(["gcloud", "iam", "service-accounts", "add-iam-policy-binding", exec_sa,
         f"--project={project}", f"--member=serviceAccount:{ci_sa}",
         "--role=roles/iam.serviceAccountUser"], args.dry_run)

    print("\n=== 7. finish in the console / with your own PAT ===")
    print(f"""
Store a GitHub personal access token (scope: repo) in Secret Manager:

  gcloud secrets create github-pat --project={project} --replication-policy=automatic
  # then add the token as a version, e.g. from a file:
  gcloud secrets versions add github-pat --project={project} --data-file=token.txt
  gcloud secrets add-iam-policy-binding github-pat --project={project} \\
      --member=serviceAccount:{dataform_agent} \\
      --role=roles/secretmanager.secretAccessor

Create the Dataform repository and link it to GitHub (console: Dataform >
Create repository > Connect with Git provider), or via the API, then record
these values as GitHub repository variables / secrets:

  WIF_PROVIDER = projects/{number}/locations/global/workloadIdentityPools/{args.pool_id}/providers/{args.provider_id}
  CI_SERVICE_ACCOUNT = {ci_sa}
  DATAFORM_SERVICE_ACCOUNT = {exec_sa}
  DATAFORM_PROJECT = {project}
  DATAFORM_LOCATION = {args.location}
  DATAFORM_REPOSITORY = dataform-cicd-poc
""")


if __name__ == "__main__":
    main()
