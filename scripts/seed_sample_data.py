#!/usr/bin/env python3
"""Create the poc_raw source tables with a small sample dataset.

This stands in for the GCS -> BigQuery landing drop so the PoC has something
to transform. Run it once per project.

  python scripts/seed_sample_data.py --project dataform-cicd-poc --location us-central1
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys

SQL = """
CREATE SCHEMA IF NOT EXISTS `{p}.poc_raw`;

CREATE OR REPLACE TABLE `{p}.poc_raw.raw_customers` AS
SELECT * FROM UNNEST([
  STRUCT('C001' AS customer_id, 'Northwind Retail' AS customer_name, 'us' AS country, DATE '2023-01-15' AS signup_date),
  STRUCT('C002', 'Baltic Foods',      'de', DATE '2023-04-02'),
  STRUCT('C003', 'Deccan Traders',    'in', DATE '2024-02-20'),
  STRUCT('C004', 'Andes Supply',      'cl', DATE '2024-09-11')
]);

CREATE OR REPLACE TABLE `{p}.poc_raw.raw_products` AS
SELECT * FROM UNNEST([
  STRUCT('P100' AS product_id, 'Widget Standard' AS product_name, 'hardware' AS category),
  STRUCT('P200', 'Widget Pro',      'hardware'),
  STRUCT('P300', 'Support Plan',    'services')
]);

CREATE OR REPLACE TABLE `{p}.poc_raw.raw_orders` AS
SELECT * FROM UNNEST([
  STRUCT('O0001' AS order_id, 'C001' AS customer_id, 'P100' AS product_id, 10 AS quantity,
         NUMERIC '25.50' AS unit_price, 'complete' AS status, TIMESTAMP '2026-12-01 09:15:00' AS order_ts),
  STRUCT('O0002', 'C002', 'P200',  3, NUMERIC '120.00', 'complete', TIMESTAMP '2026-12-02 11:00:00'),
  STRUCT('O0003', 'C003', 'P300',  1, NUMERIC '999.99', 'pending',  TIMESTAMP '2026-12-03 14:30:00'),
  STRUCT('O0004', 'C003', 'P100', 25, NUMERIC '24.00',  'complete', TIMESTAMP '2026-12-04 08:05:00'),
  STRUCT('O0005', 'C004', 'P200',  2, NUMERIC '118.75', 'complete', TIMESTAMP '2026-12-05 17:45:00')
]);
"""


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


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", required=True)
    ap.add_argument("--location", default="us-central1")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    sql = SQL.format(p=args.project)
    if args.dry_run:
        print(sql)
        return
    # Flatten to a single line before handing it to bq. On Windows bq is a .cmd
    # shim, so the argument list is turned back into a command line: embedded
    # newlines leave cmd.exe waiting for the rest of the command and the call
    # hangs with no output. The SQL carries no -- comments, so collapsing
    # whitespace is safe.
    one_line = " ".join(sql.split())
    cmd = [exe("bq"), "--project_id", args.project, "--location", args.location,
           "query", "--use_legacy_sql=false", one_line]
    print("+ bq query (seed poc_raw)")
    sys.exit(subprocess.run(cmd).returncode)


if __name__ == "__main__":
    main()
