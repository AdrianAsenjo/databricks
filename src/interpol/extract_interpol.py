"""Daily extractor for Interpol Red Notices filtered by Spain.

Runs on GitHub Actions (not Databricks or ADF: Akamai blocks Azure IPs
with 403). Downloads the full snapshot for two filters
(arrestWarrantCountryId=ES and nationality=ES), paging until the `total`
is covered, deduplicates by entity_id, enriches each notice with its
detail and uploads the JSON to ADLS Gen2 (bronze) when Azure credentials
are available. Without credentials, it leaves the snapshot as a local
file (workflow artifact).

Environment variables:
  AZURE_STORAGE_ACCOUNT  storage account (ADLS Gen2)
  AZURE_BRONZE_CONTAINER container (default: interpol)
  INTERPOL_OUTPUT_DIR    local output folder (default: out)
"""

from __future__ import annotations

import json
import os
import sys
import time
from datetime import date, timezone, datetime
from pathlib import Path

import requests

try:
    # Akamai fingerprints the TLS handshake: plain requests gets 403 from
    # datacenter IPs (Azure, GitHub runners). curl_cffi impersonates a real
    # Chrome TLS/JA3 fingerprint, which usually passes.
    from curl_cffi import requests as curl_requests
except ImportError:  # local runs without curl_cffi fall back to requests
    curl_requests = None

BASE = "https://ws-public.interpol.int/notices/v1/red"
FILTERS = [{"arrestWarrantCountryId": "ES"}, {"nationality": "ES"}]
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
    ),
    "Accept": "application/json",
    "Accept-Language": "es-ES,es;q=0.9",
}


def get_json(session, url: str, params: dict | None = None) -> dict:
    for attempt in range(4):
        r = session.get(url, params=params, headers=HEADERS, timeout=30)
        if r.status_code == 200:
            return r.json()
        if r.status_code in (429, 500, 502, 503) and attempt < 3:
            time.sleep(2**attempt * 5)
            continue
        raise RuntimeError(f"GET {url} params={params} -> HTTP {r.status_code}: {r.text[:300]}")
    raise RuntimeError("unreachable")


def fetch_filter(session, filt: dict) -> list[dict]:
    """Page until the total is collected; validate nothing is missing."""
    notices: dict[str, dict] = {}
    page = 1
    total = None
    while total is None or len(notices) < total:
        data = get_json(session, BASE, {**filt, "resultPerPage": 200, "page": page})
        total = data["total"]
        batch = data.get("_embedded", {}).get("notices", [])
        if not batch:
            break
        for n in batch:
            notices[n["entity_id"]] = n
        page += 1
    if len(notices) != total:
        raise RuntimeError(
            f"Filter {filt}: collected {len(notices)} of {total}. "
            "Incomplete snapshot, uploading nothing."
        )
    return list(notices.values())


def fetch_detail(session, entity_id: str) -> dict:
    return get_json(session, f"{BASE}/{entity_id.replace('/', '-')}")


def main() -> int:
    today = date.today().isoformat()
    if curl_requests is not None:
        session = curl_requests.Session(impersonate="chrome")
    else:
        session = requests.Session()

    by_id: dict[str, dict] = {}
    for filt in FILTERS:
        for notice in fetch_filter(session, filt):
            by_id.setdefault(notice["entity_id"], notice)
    print(f"Unique Spain notices (issuer + nationality): {len(by_id)}")

    records = []
    for entity_id, notice in sorted(by_id.items()):
        detail = fetch_detail(session, entity_id)
        records.append({**notice, "detail": detail})

    snapshot = {
        "snapshot_date": today,
        "extracted_at": datetime.now(timezone.utc).isoformat(),
        "filters": FILTERS,
        "total": len(records),
        "notices": records,
    }
    payload = json.dumps(snapshot, ensure_ascii=False, indent=2)

    out_dir = Path(os.environ.get("INTERPOL_OUTPUT_DIR", "out"))
    out_dir.mkdir(parents=True, exist_ok=True)
    local_path = out_dir / f"notices_{today}.json"
    local_path.write_text(payload, encoding="utf-8")
    print(f"Local snapshot: {local_path} ({len(payload)} bytes)")

    account = os.environ.get("AZURE_STORAGE_ACCOUNT") or None
    if not account:
        print("AZURE_STORAGE_ACCOUNT not set: skipping ADLS upload.")
        return 0

    from azure.identity import DefaultAzureCredential
    from azure.storage.blob import BlobServiceClient

    container = os.environ.get("AZURE_BRONZE_CONTAINER") or "interpol"
    blob_path = f"bronze/dt={today}/notices.json"
    client = BlobServiceClient(
        account_url=f"https://{account}.blob.core.windows.net",
        credential=DefaultAzureCredential(),
    )
    client.get_blob_client(container, blob_path).upload_blob(
        payload.encode("utf-8"), overwrite=True
    )
    print(f"Uploaded to ADLS: {container}/{blob_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
