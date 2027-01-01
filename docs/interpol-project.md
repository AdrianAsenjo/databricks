# Wanted project — Interpol (Spain)

Our own history of Interpol Red Notices filtered by Spain: who is wanted
today, what they are charged with, since when, and who disappears from the
list (presumably captured) and when. Interpol does not publish that history
nor flag captures: the notice simply vanishes. We build it with daily
snapshots and an SCD2 dimension in silver.

## Architecture

```
GitHub Actions (daily cron) ──▶ ADLS Gen2 bronze ──▶ Databricks Autoloader
   extracts from Interpol       JSON by date          cloudFiles → staging
                                                              │
                                          Delta silver SCD2 (row_hash MERGE)
                                                              │
                                                         gold / web
```

- **Ingestion runs on GitHub Actions**, not Databricks or ADF: Akamai
  returns `403 Access Denied` to Azure IPs. The workflow
  `.github/workflows/ingest-interpol.yml` runs
  `src/interpol/extract_interpol.py` daily.
- **Code in Git, data in Azure**: JSON snapshots go to the storage account
  (`truecrimen` (ADLS Gen2, hierarchical namespace enabled), resource group `EN-JA`), container `interpol`, path
  `bronze/dt=YYYY-MM-DD/notices.json` — not to the repo.
- **Upload via federated OIDC** GitHub → Azure, no stored keys. Configure
  repo variables `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`,
  `AZURE_SUBSCRIPTION_ID`, `AZURE_STORAGE_ACCOUNT=truecrimen` and optionally
  `AZURE_BRONZE_CONTAINER` (default `interpol`, already exists in truecrimen).
  Without them, the snapshot stays as a workflow artifact.
- **Extractor**: filters `arrestWarrantCountryId=ES` (Spanish warrants) and
  `nationality=ES` (Spaniards wanted by other countries), paging in a loop
  until the `total` is covered, deduplication by `entity_id`, validation
  collected = total, and per-notice detail (charges, birth, photo).
  On 2027-01-01 there were 5 public notices by issuer and 9 by nationality.
- **Silver SCD2** (`src/interpol/silver_scd2.py`, job in
  `resources/interpol_silver_job.yml`): table `dim_interpol`. Autoloader
  detects new files; change detection is the MERGE comparing `entity_id`
  + `row_hash`. Current version carries `valid_to = 9999-12-31`; the first
  version starts on 1 January of the notice year (e.g. Antonio Anglés,
  1993), with `notice_year` kept as its own column. Changed or disappeared
  notices are closed with `valid_to` = last day seen. No `closure_reason`:
  closure is read from `valid_to` and `is_current`. The full daily snapshot
  is what makes disappeared notices detectable.

## Legal and ethics

- Public Interpol data, published for citizen cooperation: reuse with
  attribution and a link to the original notice.
- A Red Notice **is not a conviction**: it is a request to locate and
  provisionally arrest pending extradition. Say "wanted for…", never
  "guilty of…".
- Disappearing from the list does not prove capture: label it "no longer
  listed as wanted".
- No addresses, family, workplace or victim data.

## Phases

1. **MVP**: Interpol ES → bronze → silver SCD2. ← this PR
2. Global: all countries + FBI Wanted API + Europol Most Wanted.
3. Enrichment: press for crime place/date, offence taxonomy.
4. Product: web search, per-person timeline, statistics.
