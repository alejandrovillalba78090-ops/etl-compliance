# pipeline/fuentes/paco_disc.py
from __future__ import annotations

import csv
import io
import logging
import time
import urllib.request
import urllib.error
from pathlib import Path
from typing import Any, Dict, List, Optional
import zipfile
import ssl

log = logging.getLogger("fuentes.paco_disc")

PACO_DISC_URL = (
    "https://paco7public7info7prod.blob.core.windows.net/"
    "paco-pulic-info/antecedentes_SIRI_sanciones_Cleaned.zip"
)

USER_AGENT = "Mozilla/5.0 (sanctions-etl/1.0; +python urllib)"


# ---------------------------------------------------------
# HTTP
# ---------------------------------------------------------

def _http_get(url: str, timeout_sec: int = 120) -> bytes:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "*/*", "Connection": "close"},
        method="GET",
    )
    ctx = ssl.create_default_context()
    with urllib.request.urlopen(req, timeout=timeout_sec, context=ctx) as resp:
        return resp.read()


def download_paco_disc_zip(dest_path: Path, max_retries: int = 4, timeout_sec: int = 120) -> None:
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    last_err: Optional[Exception] = None

    for attempt in range(1, max_retries + 1):
        try:
            log.info("Downloading PACO disciplinary ZIP (attempt %d/%d)...", attempt, max_retries)
            data = _http_get(PACO_DISC_URL, timeout_sec=timeout_sec)

            if not data[:2] == b"PK":
                raise RuntimeError("Downloaded content does not look like ZIP (missing PK header).")

            dest_path.write_bytes(data)
            log.info("Saved PACO disciplinary ZIP (%d bytes)", len(data))
            return

        except Exception as e:
            last_err = e
            sleep_s = min(2 ** attempt, 30)
            log.warning("Download failed: %s. Retrying in %ds...", e, sleep_s)
            time.sleep(sleep_s)

    raise RuntimeError(f"Failed to download PACO disciplinary ZIP: {last_err}")


# ---------------------------------------------------------
# PARSER CORREGIDO
# ---------------------------------------------------------

def _decode_bytes(b: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "latin-1"):
        try:
            return b.decode(enc)
        except UnicodeDecodeError:
            continue
    return b.decode("latin-1", errors="replace")


def _row_to_dict_paco_disc(row: list[str]) -> dict:
    """
    Mapeo CORRECTO basado en tu muestra real.
    """

    def g(i: int) -> str:
        return (row[i] if i < len(row) else "").strip()

    return {
        "RADICADO": g(0),
        "TIPO": g(1),
        "CLASE_SUJETO": g(2),
        "TIPO_DOCUMENTO": g(4),
        "NUMERO_DOCUMENTO": g(5),  # ✅ ESTE es el documento real
        "APELLIDO1": g(6),
        "APELLIDO2": g(7),
        "NOMBRE1": g(8),
        "NOMBRE2": g(9),
        "CARGO": g(10),
        "DEPARTAMENTO": g(11),
        "MUNICIPIO": g(12),
        "SANCION": g(13),
        "FECHA_ACTO": g(19),
    }


def parse_paco_disc_zip(zip_path: Path) -> Dict[str, Any]:
    log.info("Parsing PACO disciplinary ZIP: %s", zip_path)

    zbytes = zip_path.read_bytes()
    zf = zipfile.ZipFile(io.BytesIO(zbytes))

    table_names = [n for n in zf.namelist() if n.lower().endswith(".csv") or n.lower().endswith(".txt")]
    if not table_names:
        raise RuntimeError("ZIP does not contain CSV/TXT")

    out_files: List[Dict[str, Any]] = []
    total = 0

    for name in table_names:
        with zf.open(name, "r") as fp:
            text = _decode_bytes(fp.read())

        reader = csv.reader(io.StringIO(text), delimiter=",", quotechar='"')
        raw_rows = [row for row in reader if row and any((c or "").strip() for c in row)]

        # Convertir a dict con mapping correcto
        rows = [_row_to_dict_paco_disc(r) for r in raw_rows]

        out_files.append({"name": name, "rows": rows})
        total += len(rows)

    log.info("Parsed PACO disciplinary rows=%d", total)
    return {"files": out_files, "total_rows": total}