import json
import logging
import time
import urllib.request
import urllib.error
from pathlib import Path
from typing import Any, Dict, List, Optional, Union
import ssl

log = logging.getLogger("fuentes.fcpa")

USER_AGENT = "Mozilla/5.0 (sanctions-etl/1.0; +python urllib)"

# URL EXACTO dado por la prueba (puede devolver 0 hits)
FCPA_URL_PRIMARY = 'https://efts.sec.gov/LATEST/search-index?q=%22fcpa%22&forms=AP'
# Fallback: mismo endpoint sin filtro root_forms
FCPA_URL_FALLBACK = 'https://efts.sec.gov/LATEST/search-index?q=%22fcpa%22'


def _http_get(url: str, timeout_sec: int = 60) -> bytes:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json,*/*",
            "Accept-Language": "en-US,en;q=0.9,es;q=0.8",
            "Connection": "close",
        },
        method="GET",
    )
    ctx = ssl.create_default_context()
    with urllib.request.urlopen(req, timeout=timeout_sec, context=ctx) as resp:
        return resp.read()


def _looks_like_json(data: bytes) -> bool:
    s = data.lstrip()
    return s.startswith(b"{") or s.startswith(b"[")


def _json_total_hits(raw: Any) -> Optional[int]:
    # Elastic-like: raw["hits"]["total"]["value"]
    try:
        if isinstance(raw, dict) and isinstance(raw.get("hits"), dict):
            total = raw["hits"].get("total")
            if isinstance(total, dict) and "value" in total:
                return int(total["value"])
    except Exception:
        return None
    return None


def _json_hits(raw: Any) -> List[Dict[str, Any]]:
    if isinstance(raw, dict) and isinstance(raw.get("hits"), dict):
        hits = raw["hits"].get("hits")
        if isinstance(hits, list):
            return hits
    return []


def _download_with_retries(url: str, max_retries: int, timeout_sec: int) -> bytes:
    last_err: Optional[Exception] = None
    for attempt in range(1, max_retries + 1):
        try:
            log.info("Downloading FCPA Enforcement Actions from %s (attempt %d/%d)...", url, attempt, max_retries)
            data = _http_get(url, timeout_sec=timeout_sec)
            if not _looks_like_json(data):
                raise RuntimeError("Downloaded content does not look like JSON.")
            return data
        except urllib.error.HTTPError as e:
            last_err = e
            sleep_s = min(2 ** attempt, 20)
            log.warning("Download failed: %s. Retrying in %ds...", e, sleep_s)
            time.sleep(sleep_s)
        except Exception as e:
            last_err = e
            sleep_s = min(2 ** attempt, 20)
            log.warning("Download failed: %s. Retrying in %ds...", e, sleep_s)
            time.sleep(sleep_s)
    raise RuntimeError(f"Failed to download FCPA JSON after {max_retries} attempts: {last_err}")


def download_fcpa_json(
    dest_path: Path,
    max_retries: int = 4,
    timeout_sec: int = 60,
    page_size: int = 100,
    max_records: int = 1000,
) -> Dict[str, Any]:
    """
    Descarga FCPA (SEC efts) con:
      - intento primary (forms=AP),
      - fallback si 0 hits,
      - paginación best-effort con from/size,
      - persistencia en JSON consolidado:
          {"source_url", "hits_total", "hits_returned", "hits":[...]}
    Retorna metadata para el reporte.
    """
    dest_path.parent.mkdir(parents=True, exist_ok=True)

    # 1) Primary
    data_primary = _download_with_retries(FCPA_URL_PRIMARY, max_retries=max_retries, timeout_sec=timeout_sec)
    raw_primary = json.loads(data_primary.decode("utf-8", errors="ignore"))
    total_primary = _json_total_hits(raw_primary)

    base_url = FCPA_URL_PRIMARY
    if total_primary == 0:
        log.warning(
            "FCPA primary query returned 0 hits (forms=AP). Falling back to unfiltered query: %s",
            FCPA_URL_FALLBACK
        )
        base_url = FCPA_URL_FALLBACK
        data_primary = _download_with_retries(base_url, max_retries=max_retries, timeout_sec=timeout_sec)
        raw_primary = json.loads(data_primary.decode("utf-8", errors="ignore"))

    # 2) Paginación best-effort
    hits_all: List[Dict[str, Any]] = []
    total = _json_total_hits(raw_primary)
    first_page = _json_hits(raw_primary)
    hits_all.extend(first_page)

    offset = len(first_page)

    while len(hits_all) < max_records:
        if isinstance(total, int) and total >= 0 and len(hits_all) >= total:
            break

        next_url = f"{base_url}&from={offset}&size={page_size}" if "?" in base_url else f"{base_url}?from={offset}&size={page_size}"

        try:
            data_next = _download_with_retries(next_url, max_retries=2, timeout_sec=timeout_sec)
            raw_next = json.loads(data_next.decode("utf-8", errors="ignore"))
            next_hits = _json_hits(raw_next)
            if not next_hits:
                break
            hits_all.extend(next_hits)
            offset += len(next_hits)
        except Exception as e:
            # Si el endpoint no soporta from/size o hay bloqueo, no tumbar el pipeline.
            log.warning("FCPA pagination stopped (cannot fetch %s): %s", next_url, e)
            break

    consolidated = {
        "source_url": base_url,
        "hits_total": total,
        "hits_returned": min(len(hits_all), max_records),
        "hits": hits_all[:max_records],
    }

    dest_path.write_text(json.dumps(consolidated, ensure_ascii=False), encoding="utf-8")
    log.info(
        "Saved FCPA JSON to %s (%d bytes) [returned=%d]",
        dest_path, dest_path.stat().st_size, consolidated["hits_returned"]
    )

    return {
        "used_url": base_url,
        "hits_total": total,
        "hits_returned": consolidated["hits_returned"],
        "saved_path": str(dest_path),
        "page_size": page_size,
        "max_records": max_records,
    }


def parse_fcpa_json(json_path: Path) -> List[Dict[str, Any]]:
    """
    Parsea el JSON consolidado guardado por download_fcpa_json().
    """
    log.info("Parsing FCPA JSON: %s", json_path)
    raw = json.loads(json_path.read_text(encoding="utf-8", errors="ignore"))

    hits = []
    if isinstance(raw, dict) and isinstance(raw.get("hits"), list):
        hits = raw["hits"]
    elif isinstance(raw, dict) and isinstance(raw.get("hits"), dict):
        hits = raw["hits"].get("hits") or []

    out: List[Dict[str, Any]] = []

    for h in hits:
        if isinstance(h, dict) and "_source" in h:
            src = h.get("_source") or {}
            hid = h.get("_id") or src.get("id") or src.get("document_id")
        else:
            src = h if isinstance(h, dict) else {}
            hid = src.get("id") or src.get("document_id")

        title = (
            src.get("displayTitle")
            or src.get("title")
            or src.get("file_description")
            or src.get("file_name")
            or src.get("filename")
            or src.get("name")
        )

        listed_on = src.get("file_date") or src.get("filedAt") or src.get("date") or src.get("timestamp")

        source_uid = str(hid or "")
        if not source_uid:
            continue

        out.append(
            {
                "source_uid": source_uid,
                "full_name": str(title) if title else None,
                "aliases": [],
                "nationalities": [],
                "date_of_birth": None,
                "document_number": None,
                "listed_on": str(listed_on) if listed_on else None,
                "reason": None,
            }
        )

    log.info("Parsed %d FCPA hits", len(out))
    return out