"""Extractor diario de Red Notices de Interpol filtradas por España.

Se ejecuta en GitHub Actions (no en Databricks ni ADF: Akamai bloquea las
IP de Azure con 403). Descarga el snapshot completo de dos filtros
(arrestWarrantCountryId=ES y nationality=ES), paginando hasta cubrir el
`total`, deduplica por entity_id, enriquece con el detalle de cada aviso
y sube el JSON a ADLS Gen2 (bronze) si hay credenciales de Azure.
Sin credenciales, deja el snapshot como fichero local (artifact del workflow).

Variables de entorno:
  AZURE_STORAGE_ACCOUNT  cuenta de storage (ADLS Gen2)
  AZURE_BRONZE_CONTAINER contenedor bronze (defecto: bronze)
  INTERPOL_OUTPUT_DIR    carpeta local de salida (defecto: out)
"""

from __future__ import annotations

import json
import os
import sys
import time
from datetime import date, timezone, datetime
from pathlib import Path

import requests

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


def get_json(session: requests.Session, url: str, params: dict | None = None) -> dict:
    for attempt in range(4):
        r = session.get(url, params=params, headers=HEADERS, timeout=30)
        if r.status_code == 200:
            return r.json()
        if r.status_code in (429, 500, 502, 503) and attempt < 3:
            time.sleep(2**attempt * 5)
            continue
        raise RuntimeError(f"GET {url} params={params} -> HTTP {r.status_code}: {r.text[:300]}")
    raise RuntimeError("unreachable")


def fetch_filter(session: requests.Session, filt: dict) -> list[dict]:
    """Pagina hasta recoger el total; valida que no falta ninguno."""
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
            f"Filtro {filt}: recogidos {len(notices)} de {total}. "
            "Snapshot incompleto, no se sube nada."
        )
    return list(notices.values())


def fetch_detail(session: requests.Session, entity_id: str) -> dict:
    return get_json(session, f"{BASE}/{entity_id.replace('/', '-')}")


def main() -> int:
    today = date.today().isoformat()
    session = requests.Session()

    by_id: dict[str, dict] = {}
    for filt in FILTERS:
        for notice in fetch_filter(session, filt):
            by_id.setdefault(notice["entity_id"], notice)
    print(f"Avisos únicos España (emisor + nacionalidad): {len(by_id)}")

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
    local_path = out_dir / f"avisos_{today}.json"
    local_path.write_text(payload, encoding="utf-8")
    print(f"Snapshot local: {local_path} ({len(payload)} bytes)")

    account = os.environ.get("AZURE_STORAGE_ACCOUNT")
    if not account:
        print("AZURE_STORAGE_ACCOUNT no definido: se omite la subida a ADLS.")
        return 0

    from azure.identity import DefaultAzureCredential
    from azure.storage.blob import BlobServiceClient

    container = os.environ.get("AZURE_BRONZE_CONTAINER", "bronze")
    blob_path = f"interpol/dt={today}/avisos.json"
    client = BlobServiceClient(
        account_url=f"https://{account}.blob.core.windows.net",
        credential=DefaultAzureCredential(),
    )
    client.get_blob_client(container, blob_path).upload_blob(
        payload.encode("utf-8"), overwrite=True
    )
    print(f"Subido a ADLS: {container}/{blob_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
