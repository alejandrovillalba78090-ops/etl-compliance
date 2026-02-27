# pipeline/quality/quality_checks.py
from __future__ import annotations

import argparse
import csv
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from pipeline.normalizacion.database import AnalyticsDB


@dataclass
class RuleResult:
    rule_id: str
    passed: bool
    severity: str  # "ERROR" | "WARN"
    message: str
    sample_rows: List[Dict[str, Any]]


def _utc_today_date() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def _safe_json_loads(s: Any) -> Tuple[bool, Optional[Any]]:
    if s is None:
        return False, None
    if isinstance(s, (list, dict)):
        return True, s
    try:
        return True, json.loads(str(s))
    except Exception:
        return False, None


def _load_terceros_ids(terceros_csv: Path) -> set[str]:
    ids: set[str] = set()
    with terceros_csv.open("r", encoding="utf-8", newline="") as f:
        r = csv.DictReader(f)
        for row in r:
            tid = str(row.get("id_tercero") or "").strip()
            if tid:
                ids.add(tid)
    return ids


def _load_alerts_ids(alerts_csv: Path) -> List[Tuple[str, str]]:
    pairs: List[Tuple[str, str]] = []
    with alerts_csv.open("r", encoding="utf-8", newline="") as f:
        r = csv.DictReader(f)
        for row in r:
            tid = str(row.get("id_tercero") or "").strip()
            sid = str(row.get("id_registro") or "").strip()
            if tid or sid:
                pairs.append((tid, sid))
    return pairs


# ----------------------------
# RULES over canonical sanctions
# ----------------------------
def rule_001_fuente_not_null(db: AnalyticsDB, sample_n: int = 10) -> RuleResult:
    with db._connect() as conn:
        rows = conn.execute(
            """
            SELECT fuente, source_uid, id_registro
            FROM sanctions
            WHERE fuente IS NULL OR TRIM(fuente) = ''
            LIMIT ?
            """,
            (sample_n,),
        ).fetchall()

    passed = len(rows) == 0
    return RuleResult(
        rule_id="R001",
        passed=passed,
        severity="ERROR",
        message="fuente no puede ser NULL/vacía",
        sample_rows=[dict(r) for r in rows],
    )


def rule_002_source_uid_not_null(db: AnalyticsDB, sample_n: int = 10) -> RuleResult:
    with db._connect() as conn:
        rows = conn.execute(
            """
            SELECT fuente, source_uid, id_registro
            FROM sanctions
            WHERE source_uid IS NULL OR TRIM(source_uid) = ''
            LIMIT ?
            """,
            (sample_n,),
        ).fetchall()

    passed = len(rows) == 0
    return RuleResult(
        rule_id="R002",
        passed=passed,
        severity="ERROR",
        message="source_uid no puede ser NULL/vacío (rompe idempotencia)",
        sample_rows=[dict(r) for r in rows],
    )


def rule_003_no_active_source_zero_records(db: AnalyticsDB, expected_sources: List[str]) -> RuleResult:
    """
    Ninguna fuente de la lista esperada debe quedar en 0 activos.
    """
    with db._connect() as conn:
        counts = conn.execute(
            """
            SELECT fuente, COUNT(*) AS c
            FROM sanctions
            WHERE activo = 1
            GROUP BY fuente
            """
        ).fetchall()

    by_source = {str(r["fuente"]): int(r["c"]) for r in counts}
    zeros = []
    for src in expected_sources:
        if by_source.get(src, 0) == 0:
            zeros.append({"fuente": src, "activos": 0})

    passed = len(zeros) == 0
    return RuleResult(
        rule_id="R003",
        passed=passed,
        severity="ERROR",
        message="ninguna fuente esperada debe quedar con 0 registros activos",
        sample_rows=zeros,
    )


def rule_004_aliases_json_must_be_list(db: AnalyticsDB, sample_n: int = 10) -> RuleResult:
    bad = []
    with db._connect() as conn:
        rows = conn.execute(
            """
            SELECT fuente, source_uid, id_registro, aliases_json
            FROM sanctions
            WHERE aliases_json IS NULL
               OR TRIM(aliases_json) = ''
            LIMIT ?
            """,
            (sample_n,),
        ).fetchall()

    # null/empty es inválido para este check (queremos siempre "[]")
    for r in rows:
        bad.append(dict(r))

    # ahora revisar JSON válido y tipo list
    with db._connect() as conn:
        rows2 = conn.execute(
            """
            SELECT fuente, source_uid, id_registro, aliases_json
            FROM sanctions
            WHERE aliases_json IS NOT NULL AND TRIM(aliases_json) <> ''
            """
        ).fetchall()

    for r in rows2:
        ok, obj = _safe_json_loads(r["aliases_json"])
        if (not ok) or (not isinstance(obj, list)):
            bad.append({"fuente": r["fuente"], "source_uid": r["source_uid"], "id_registro": r["id_registro"], "aliases_json": r["aliases_json"]})
            if len(bad) >= sample_n:
                break

    passed = len(bad) == 0
    return RuleResult(
        rule_id="R004",
        passed=passed,
        severity="ERROR",
        message="aliases_json debe ser JSON válido y de tipo lista (ej: [])",
        sample_rows=bad[:sample_n],
    )


def rule_005_fecha_sancion_not_future(db: AnalyticsDB, sample_n: int = 10) -> RuleResult:
    today = _utc_today_date()
    with db._connect() as conn:
        rows = conn.execute(
            """
            SELECT fuente, source_uid, id_registro, fecha_sancion
            FROM sanctions
            WHERE fecha_sancion IS NOT NULL
              AND TRIM(fecha_sancion) <> ''
              AND fecha_sancion > ?
            LIMIT ?
            """,
            (today, sample_n),
        ).fetchall()

    passed = len(rows) == 0
    return RuleResult(
        rule_id="R005",
        passed=passed,
        severity="ERROR",
        message=f"fecha_sancion no puede ser futura (hoy UTC={today})",
        sample_rows=[dict(r) for r in rows],
    )


def rule_006_hash_unique_per_fuente_source_uid(db: AnalyticsDB, sample_n: int = 10) -> RuleResult:
    """
    Unicidad: (fuente, source_uid) => un solo hash_contenido
    """
    with db._connect() as conn:
        rows = conn.execute(
            """
            SELECT fuente, source_uid, COUNT(DISTINCT hash_contenido) AS hashes, COUNT(*) AS filas
            FROM sanctions
            GROUP BY fuente, source_uid
            HAVING COUNT(DISTINCT hash_contenido) > 1
            LIMIT ?
            """,
            (sample_n,),
        ).fetchall()

    passed = len(rows) == 0
    return RuleResult(
        rule_id="R006",
        passed=passed,
        severity="ERROR",
        message="hash_contenido debe ser estable/unico por (fuente, source_uid) (si cambia, debe ser 1 fila actual por key)",
        sample_rows=[dict(r) for r in rows],
    )


def rule_007_id_registro_unique(db: AnalyticsDB, sample_n: int = 10) -> RuleResult:
    with db._connect() as conn:
        rows = conn.execute(
            """
            SELECT id_registro, COUNT(*) AS c
            FROM sanctions
            GROUP BY id_registro
            HAVING COUNT(*) > 1
            LIMIT ?
            """,
            (sample_n,),
        ).fetchall()

    passed = len(rows) == 0
    return RuleResult(
        rule_id="R007",
        passed=passed,
        severity="ERROR",
        message="id_registro debe ser único (UUIDv5 colisionado o source_uid vacío)",
        sample_rows=[dict(r) for r in rows],
    )


# ----------------------------
# RULES over matching outputs
# ----------------------------
def rule_101_matching_alerts_referential_integrity(
    db: AnalyticsDB,
    alerts_csv: Path,
    terceros_csv: Path,
    sample_n: int = 10,
) -> RuleResult:
    terceros_ids = _load_terceros_ids(terceros_csv)

    with db._connect() as conn:
        sanc_ids = {str(r["id_registro"]) for r in conn.execute("SELECT id_registro FROM sanctions").fetchall()}

    bad = []
    for tid, sid in _load_alerts_ids(alerts_csv):
        if (tid not in terceros_ids) or (sid not in sanc_ids):
            bad.append({"id_tercero": tid, "id_registro": sid, "tercero_exists": tid in terceros_ids, "sanction_exists": sid in sanc_ids})
            if len(bad) >= sample_n:
                break

    passed = len(bad) == 0
    return RuleResult(
        rule_id="R101",
        passed=passed,
        severity="ERROR",
        message="toda alerta debe referenciar id_tercero e id_registro existentes",
        sample_rows=bad,
    )


# ----------------------------
# Runner
# ----------------------------
def run_all(
    db_path: Path,
    expected_sources: List[str],
    alerts_csv: Optional[Path],
    terceros_csv: Optional[Path],
) -> Dict[str, Any]:
    db = AnalyticsDB(db_path)

    results: List[RuleResult] = [
        rule_001_fuente_not_null(db),
        rule_002_source_uid_not_null(db),
        rule_003_no_active_source_zero_records(db, expected_sources=expected_sources),
        rule_004_aliases_json_must_be_list(db),
        rule_005_fecha_sancion_not_future(db),
        rule_006_hash_unique_per_fuente_source_uid(db),
        rule_007_id_registro_unique(db),
    ]

    # matching referential integrity (si pasas paths)
    if alerts_csv and terceros_csv and alerts_csv.exists() and terceros_csv.exists():
        results.append(rule_101_matching_alerts_referential_integrity(db, alerts_csv=alerts_csv, terceros_csv=terceros_csv))
    else:
        results.append(
            RuleResult(
                rule_id="R101",
                passed=True,
                severity="WARN",
                message="saltado: no se proveyó alerts_csv/terceros_csv o no existen",
                sample_rows=[],
            )
        )

    passed_all = all(r.passed or r.severity == "WARN" for r in results)

    return {
        "passed": bool(passed_all),
        "expected_sources": expected_sources,
        "rules": [
            {
                "rule_id": r.rule_id,
                "passed": r.passed,
                "severity": r.severity,
                "message": r.message,
                "sample_rows": r.sample_rows,
            }
            for r in results
        ],
        "summary": {
            "total_rules": len(results),
            "failed_rules": [r.rule_id for r in results if (not r.passed and r.severity == "ERROR")],
            "warn_rules": [r.rule_id for r in results if (not r.passed and r.severity == "WARN")],
        },
        "generated_at_utc": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
    }


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser()
    p.add_argument("--db", required=True, help="Ruta a analytics.db")
    p.add_argument("--out", default="reportes/quality_report.json", help="Salida JSON de calidad")
    p.add_argument("--expected-sources", default="OFAC,UN,EU,FCPA,PACO_DISC,PACO_PENAL,WORLD_BANK")
    p.add_argument("--alerts", default="", help="Opcional: CSV de alertas (matching)")
    p.add_argument("--terceros", default="", help="Opcional: CSV de terceros")
    return p.parse_args(argv)


def main() -> int:
    args = parse_args()
    expected_sources = [s.strip() for s in str(args.expected_sources).split(",") if s.strip()]

    alerts = Path(args.alerts) if args.alerts else None
    terceros = Path(args.terceros) if args.terceros else None

    report = run_all(
        db_path=Path(args.db),
        expected_sources=expected_sources,
        alerts_csv=alerts,
        terceros_csv=terceros,
    )

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    if report["passed"]:
        print(f"[OK] Calidad PASS -> {out}")
        return 0
    else:
        print(f"[FAIL] Calidad FAIL -> {out}")
        print("Failed rules:", report["summary"]["failed_rules"])
        return 2


if __name__ == "__main__":
    raise SystemExit(main())