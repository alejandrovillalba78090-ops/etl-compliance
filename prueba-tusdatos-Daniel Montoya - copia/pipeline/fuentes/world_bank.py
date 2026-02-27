# pipeline/fuentes/world_bank.py
from __future__ import annotations

import json
import logging
import math
import time
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

log = logging.getLogger("fuentes.world_bank")

WB_API_URL = "https://apigwext.worldbank.org/dvsvc/v1.0/json/APPLICATION/ADOBE_EXPRNCE_MGR/FIRM/SANCTIONED_FIRM"
WB_API_KEY = "z9duUaFUiEUYSHs97CU38fcZO7ipOPvm"


def _http_get_json(
    url: str,
    timeout_sec: int = 40,
    retries: int = 4,
    backoff_base: float = 2.0,
) -> Dict[str, Any]:
    last_err: Optional[Exception] = None

    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": "Mozilla/5.0 (sanctions-etl)",
                    "Accept": "application/json",
                    "apikey": WB_API_KEY,
                },
                method="GET",
            )

            with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                raw = resp.read()

            return json.loads(raw.decode("utf-8", errors="replace"))

        except Exception as e:
            last_err = e
            wait = backoff_base ** (attempt - 1)
            log.warning(
                "WorldBank API failed (attempt %s/%s): %s. Retrying in %ss...",
                attempt,
                retries,
                e,
                int(wait),
            )
            time.sleep(wait)

    raise RuntimeError(f"Failed to download World Bank data after {retries} attempts: {last_err}")


def scrape_world_bank_debarred_all(
    timeout_sec: int = 40,
    page_size: int = 200,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """
    Scraper resiliente para World Bank Debarred.

    - Replica el comportamiento del frontend (consume endpoint JSON).
    - Implementa paginación simulada interna.
    - Reporta número de páginas calculadas.
    """

    t0 = time.time()
    data = _http_get_json(WB_API_URL, timeout_sec=timeout_sec)

    rows = (((data or {}).get("response") or {}).get("ZPROCSUPP")) or []
    if not isinstance(rows, list):
        rows = []

    total_rows = len(rows)

    if page_size <= 0:
        page_size = total_rows or 1

    pages = math.ceil(total_rows / page_size) if total_rows else 1

    # Simulación de navegación paginada
    collected: List[Dict[str, Any]] = []

    for page in range(pages):
        start = page * page_size
        end = start + page_size
        page_rows = rows[start:end]
        collected.extend(page_rows)

    meta = {
        "mode": "api_json (frontend-backed)",
        "pagination": "simulated",
        "page_size": page_size,
        "pages": pages,
        "total_rows": total_rows,
        "returned_rows": len(collected),
        "elapsed_sec": round(time.time() - t0, 4),
        "api_url": WB_API_URL,
    }

    log.info(
        "WorldBank debarred: total_rows=%s pages=%s page_size=%s",
        total_rows,
        pages,
        page_size,
    )

    return collected, meta