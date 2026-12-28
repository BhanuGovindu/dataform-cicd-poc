# Dataform CI/CD PoC (BigQuery / GCP)

A working reference for moving ELT code through **PR -> dev -> staging -> prod**
with Git as the single source of truth.

One commit, four environments. The code never changes between environments;
only the *compilation overrides* in `environments/*.json` do, so staging runs
byte-identical SQL logic against `poc_biz_stg` instead of `poc_biz_prd`.

| Trigger                    | Pipeline                            | What runs                                            | Where it lands                 |
|----------------------------|-------------------------------------|------------------------------------------------------|--------------------------------|
| Pull request               | `.github/workflows/pr-validate.yml` | format gate, compile, full run in a sandbox           | `poc_*_pr<N>` (dropped later)  |
| PR closed                  | `.github/workflows/pr-cleanup.yml`  | drop the sandbox datasets                             | -                              |
| Merge to `develop`         | `.github/workflows/deploy-dev.yml`  | incremental run                                       | `poc_*_dev`                    |
| Merge to `main`            | `.github/workflows/deploy-staging.yml` | full-refresh run                                   | `poc_*_stg`                    |
| Git tag `v*` (+ approval)  | `.github/workflows/deploy-prod.yml` | pin release config to the tag, run, refresh schedule  | `poc_*_prd`                    |
| Cron 02:00 IST             | Dataform workflow config `prod-daily` | scheduled run of the pinned prod release            | `poc_*_prd`                    |

Cloud Build equivalents live in `cloudbuild/` if GitHub Actions is not an option.

## Quick start

```bash
python scripts/setup_gcp.py --project <PROJECT> --github-repo <owner/repo> --dry-run
python scripts/setup_gcp.py --project <PROJECT> --github-repo <owner/repo>
python scripts/seed_sample_data.py --project <PROJECT>

export DATAFORM_PROJECT=<PROJECT> DATAFORM_LOCATION=us-central1 DATAFORM_REPOSITORY=dataform-cicd-poc
python scripts/simulate_cicd.py --branch feature/demo --pr-number 1 --tag v0.1.0
```

## Local development

```bash
npm install -g @dataform/cli@3.3.0
dataform compile                                  # offline, no credentials
dataform compile --schema-suffix=dev --vars=env=dev
dataform format                                   # run before every commit
```

> Two version rules:
> * Dataform Core 3.x rejects a `package.json` or `node_modules` at the project
>   root. Install the CLI globally, never into the repository.
> * `@dataform/cli` 3.3.x requires **Node 24.15.0 or later** and refuses to run
>   on anything older. The CLI version and `dataformCoreVersion` in
>   `workflow_settings.yaml` are independent: the CLI is your local tool, the
>   core version is what the Dataform service compiles with.

## Branch model

```
feature/*  --PR-->  develop  --PR-->  main  --tag v*-->  prod
   |                   |                |                  |
 sandbox             dev run        staging run      approved release
```

See the runbook (`Dataform-CICD-Runbook.docx`) for the full setup, IAM model
and step-by-step runs.
