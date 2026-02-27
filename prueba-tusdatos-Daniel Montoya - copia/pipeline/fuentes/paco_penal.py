# pipeline/fuentes/paco_penal.py
from __future__ import annotations

import csv
import io
import logging
import ssl
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Dict, List, Optional

log = logging.getLogger("fuentes.paco_penal")

PACO_PENAL_URL = (
    "https://paco7public7info7prod.blob.core.windows.net/"
    "paco-pulic-info/sanciones_penales_FGN.csv"
)

USER_AGENT = "Mozilla/5.0 (sanctions-etl/1.0; +python urllib)"


# -------------------------
# HTTP helpers
# -------------------------
def _http_get(url: str, timeout_sec: int = 120) -> bytes:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "*/*",
            "Connection": "close",
        },
        method="GET",
    )
    ctx = ssl.create_default_context()
    with urllib.request.urlopen(req, timeout=timeout_sec, context=ctx) as resp:
        return resp.read()


def download_paco_penal_csv(dest_path: Path, max_retries: int = 4, timeout_sec: int = 120) -> None:
    """
    Descarga el CSV de sanciones penales (FGN) con reintentos y backoff exponencial.
    """
    dest_path.parent.mkdir(parents=True, exist_ok=True)

    last_err: Optional[Exception] = None
    for attempt in range(1, max_retries + 1):
        try:
            log.info(
                "Downloading PACO penal CSV from %s (attempt %d/%d)...",
                PACO_PENAL_URL,
                attempt,
                max_retries,
            )
            data = _http_get(PACO_PENAL_URL, timeout_sec=timeout_sec)

            # Validación mínima
            if len(data) < 100 or b"," not in data:
                raise RuntimeError("Downloaded content does not look like a CSV (too small or missing commas).")

            dest_path.write_bytes(data)
            log.info("Saved PACO penal CSV to %s (%d bytes)", dest_path, len(data))
            return

        except urllib.error.HTTPError as e:
            last_err = e
            sleep_s = min(2 ** attempt, 30)
            log.warning("Download failed: %s. Retrying in %ds...", e, sleep_s)
            time.sleep(sleep_s)

        except Exception as e:
            last_err = e
            sleep_s = min(2 ** attempt, 30)
            log.warning("Download failed: %s. Retrying in %ds...", e, sleep_s)
            time.sleep(sleep_s)

    raise RuntimeError(f"Failed to download PACO penal CSV after {max_retries} attempts: {last_err}")


# -------------------------
# Parsing helpers
# -------------------------
def _decode_bytes(b: bytes) -> str:
    """
    Intenta decodificar el CSV con encodings típicos.
    """
    for enc in ("utf-8-sig", "utf-8", "latin-1"):
        try:
            return b.decode(enc)
        except UnicodeDecodeError:
            continue
    return b.decode("latin-1", errors="replace")


def _normalize_header(h: str) -> str:
    """
    Normaliza headers para que el normalizador siempre vea las mismas keys:
      AÃ‘O_ACTUACION / AÑO_ACTUACION -> ANIO_ACTUACION
      espacios -> _
      uppercase
    """
    if h is None:
        return ""

    h = h.strip()

    # Mojibake frecuente
    h = (
        h.replace("AÃ‘O", "ANIO")
         .replace("AÑO", "ANIO")
         .replace("Ã‘", "N")
         .replace("Ñ", "N")
    )

    h = h.replace("\ufeff", "")  # BOM si quedara
    h = h.replace(" ", "_").replace("-", "_")
    return h.upper()


def parse_paco_penal_csv(csv_path: Path) -> List[Dict[str, str]]:
    """
    Parsea el CSV a lista de dicts con headers normalizados.

    Keys esperadas (normalizadas):
      ID, DEPARTAMENTO, MUNICIPIO_ID, CODIGO_DANE_MUNICIPIO, MPIO,
      TITULO, CAPITULO, ARTICULO, ANIO_ACTUACION
    """
    log.info("Parsing PACO penal CSV: %s", csv_path)

    raw = csv_path.read_bytes()
    text = _decode_bytes(raw)

    reader = csv.DictReader(io.StringIO(text), delimiter=",")
    rows: List[Dict[str, str]] = []

    for row in reader:
        if not row:
            continue

        fixed = {_normalize_header(k): (v.strip() if isinstance(v, str) else v) for k, v in row.items()}

        # saltar filas vacías
        if not any((v or "").strip() for v in fixed.values() if isinstance(v, str)):
            continue

        rows.append(fixed)

    log.info("Parsed %d PACO penal rows", len(rows))

    # Debug útil (puedes quitarlo luego)
    if rows:
        sample_keys = sorted(list(rows[0].keys()))
        log.info("PACO penal sample keys (first 30): %s", sample_keys[:30])
        log.info(
            "PACO penal first row sample: %s",
            {k: rows[0].get(k) for k in (
                "ID", "DEPARTAMENTO", "MUNICIPIO_ID", "CODIGO_DANE_MUNICIPIO",
                "MPIO", "TITULO", "CAPITULO", "ARTICULO", "ANIO_ACTUACION"
            )},
        )

    return rows