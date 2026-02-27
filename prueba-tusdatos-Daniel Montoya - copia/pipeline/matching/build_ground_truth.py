# pipeline/matching/build_ground_truth.py
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from pipeline.normalizacion.database import AnalyticsDB


def _clean(s: Any) -> str:
    if s is None:
        return ""
    return str(s).strip()


def _load_manifest_matches(manifest_obj: Dict[str, Any]) -> List[Dict[str, Any]]:
    # Tu JSON trae "matches_manifest": [ ... ]
    mm = manifest_obj.get("matches_manifest")
    if isinstance(mm, list):
        return [x for x in mm if isinstance(x, dict)]
    return []


def _fetch_id_registro_by_pk(db: AnalyticsDB, fuente: str, source_uid: str) -> Optional[str]:
    # Busca EXACTO por PK (fuente, source_uid)
    with db._connect() as conn:
        row = conn.execute(
            """
            SELECT id_registro
            FROM sanctions
            WHERE fuente=? AND source_uid=?
            LIMIT 1
            """,
            (fuente, source_uid),
        ).fetchone()
    if not row:
        return None
    return str(row["id_registro"]).strip()


def _fetch_id_registro_by_doc(db: AnalyticsDB, fuente: str, doc: str) -> Optional[str]:
    # Fallback: si por PK no aparece, intenta por número_documento dentro de la misma fuente
    with db._connect() as conn:
        row = conn.execute(
            """
            SELECT id_registro
            FROM sanctions
            WHERE fuente=? AND numero_documento=?
            LIMIT 1
            """,
            (fuente, doc),
        ).fetchone()
    if not row:
        return None
    return str(row["id_registro"]).strip()


def build_ground_truth(db_path: Path, manifest_path: Path, out_csv: Path) -> Dict[str, Any]:
    db = AnalyticsDB(db_path)
    obj = json.loads(manifest_path.read_text(encoding="utf-8"))

    planted = _load_manifest_matches(obj)

    rows_out: List[Dict[str, str]] = []
    missing: List[Dict[str, str]] = []

    for m in planted:
        id_tercero = _clean(m.get("id_tercero"))
        fuente = _clean(m.get("base_fuente"))
        source_uid = _clean(m.get("base_source_uid"))
        doc = _clean(m.get("base_numero_documento"))

        if not id_tercero or not fuente:
            continue

        id_registro = None

        # 1) Preferido: PK (fuente, source_uid)
        if source_uid:
            id_registro = _fetch_id_registro_by_pk(db, fuente, source_uid)

        # 2) Fallback: por documento (misma fuente)
        if not id_registro and doc:
            id_registro = _fetch_id_registro_by_doc(db, fuente, doc)

        if id_registro:
            rows_out.append({"id_tercero": id_tercero, "id_registro_esperado": id_registro})
        else:
            missing.append(
                {
                    "id_tercero": id_tercero,
                    "base_fuente": fuente,
                    "base_source_uid": source_uid,
                    "base_numero_documento": doc,
                    "match_type": _clean(m.get("match_type")),
                }
            )

    out_csv.parent.mkdir(parents=True, exist_ok=True)
    with out_csv.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["id_tercero", "id_registro_esperado"])
        w.writeheader()
        w.writerows(rows_out)

    # Es útil guardar los que no mapearon para depurar
    missing_path = out_csv.with_suffix(".missing.json")
    missing_path.write_text(json.dumps(missing, ensure_ascii=False, indent=2), encoding="utf-8")

    return {
        "db": str(db_path),
        "manifest": str(manifest_path),
        "out_csv": str(out_csv),
        "planted_in_manifest": len(planted),
        "terceros_con_ground_truth": len(rows_out),
        "missing_count": len(missing),
        "missing_dump": str(missing_path),
        "hint": "Si missing_count>0, revisa que la DB tenga PACO_DISC cargado y que source_uid coincida con base_source_uid.",
    }


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser()
    p.add_argument("--db", required=True, help="Ruta a analytics.db")
    p.add_argument("--manifest", required=True, help="Ruta a terceros_matches_manifest.json")
    p.add_argument("--out", default="data/terceros/ground_truth.csv", help="Ruta salida ground_truth.csv")
    return p.parse_args()


def main() -> int:
    args = parse_args()
    meta = build_ground_truth(Path(args.db), Path(args.manifest), Path(args.out))
    print(json.dumps(meta, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())