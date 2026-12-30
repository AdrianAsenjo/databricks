# Databricks Asset Bundles

This repository contains Databricks Asset Bundle configuration and source code for the DEV workspace.

## Repository layout

- `databricks.yml`: bundle configuration and DEV target.
- `resources/snapshots_job.yml`: job definition for appending snapshot timestamps.
- `src/snapshots.py`: notebook that creates the managed Delta table if needed and appends one execution timestamp.
- `resources/ibex_job.yml`: manual job definition for the IBEX daily Delta load.
- `src/ibex.py`: notebook that validates a daily CSV with company name, closing quote, and date, then merges it into `market_es.ibex.ibex`.

The job uses serverless compute and has no schedule, so it can be triggered manually during development.

## Deploy and run

From the repository root, with the Databricks CLI authenticated to the DEV workspace:

```sh
databricks bundle validate --target dev
databricks bundle deploy --target dev
databricks bundle run --target dev snapshots_job
```

The job identity needs permission to use catalog `datafact` and schema `data_model`, create the table, and insert rows.

## IBEX CSV load

The `ibex_job` has no schedule while the market-data source and run time are being confirmed. Provide these notebook task parameters when running it manually:

- `source_path`: a Spark-readable CSV path, for example a Unity Catalog Volume or an ADLS path available to the job.
- `delimiter`: one-character CSV delimiter; defaults to `,`.

The CSV must contain exactly 35 rows for one trade date and these headers: `trade_date,company_name,quote_value`. Dates must use `YYYY-MM-DD`; quote values must use a dot decimal separator and must not contain thousands separators.

The notebook rejects empty or malformed batches, partial batches, and duplicate `trade_date + company_name` keys before writing. It creates schema `market_es.ibex` and Delta table `market_es.ibex.ibex` if needed, then uses `MERGE` so rerunning the same date updates existing companies instead of appending duplicates. The CSV is read in place and is not copied to a raw archive.
