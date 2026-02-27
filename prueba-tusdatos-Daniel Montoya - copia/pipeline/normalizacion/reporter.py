# pipeline/normalizacion/reporter.py
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Optional

from pipeline.normalizacion.database import AnalyticsDB


def _db_snapshot(db: AnalyticsDB) -> Dict[str, Any]:
    """
    Snapshot simple: columnas + primeros 5 registros.
    (No rompe si algo falla; lo deja vacío.)
    """
    out: Dict[str, Any] = {}
    try:
        with db._connect() as conn:  # ok aquí para snapshot interno
            cols = conn.execute("PRAGMA table_info(sanctions)").fetchall()
            out["sanctions_columns"] = cols

            rows = conn.execute("SELECT * FROM sanctions ORDER BY updated_at DESC LIMIT 5").fetchall()
            out["sanctions_first_5"] = rows
    except Exception:
        out["sanctions_columns"] = []
        out["sanctions_first_5"] = []
    return out


def write_report(report_path: Path, report_obj: Dict[str, Any], db: Optional[AnalyticsDB] = None) -> None:
    report_path.parent.mkdir(parents=True, exist_ok=True)

    if db is not None:
        report_obj = dict(report_obj)  # copia
        report_obj["db_snapshot"] = _db_snapshot(db)

    report_path.write_text(json.dumps(report_obj, ensure_ascii=False, indent=2), encoding="utf-8")