# run_pipeline.py
from __future__ import annotations

import argparse
import logging
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

from pipeline.normalizacion.database import AnalyticsDB
from pipeline.normalizacion.change_detection import apply_changes_for_source
from pipeline.normalizacion.reporter import write_report

from pipeline.fuentes.ofac import download_ofac_sdn, parse_ofac_sdn
from pipeline.fuentes.un import download_un_consolidated, parse_un_consolidated
from pipeline.fuentes.eu import download_eu_sanctions, parse_eu_sanctions
from pipeline.fuentes.fcpa import download_fcpa_json, parse_fcpa_json
from pipeline.fuentes.paco_disc import download_paco_disc_zip, parse_paco_disc_zip
from pipeline.fuentes.paco_penal import download_paco_penal_csv, parse_paco_penal_csv
from pipeline.fuentes.world_bank import scrape_world_bank_debarred_all

from pipeline.normalizacion.normalizer import (
    normalize_ofac_records_to_canonical,
    normalize_un_records_to_canonical,
    normalize_eu_records_to_canonical,
    normalize_fcpa_records_to_canonical,
    normalize_paco_disc_records_to_canonical,
    normalize_paco_penal_records_to_canonical,
    normalize_world_bank_records_to_canonical,
)

log = logging.getLogger("run_pipeline")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def setup_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s - %(message)s",
    )


def parse_args(argv: List[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser()
    p.add_argument("--env", default="local", choices=["local"], help="Entorno de ejecución")
    p.add_argument("--log-level", default="INFO")
    p.add_argument(
        "--only",
        default="",
        help="Ejecutar solo fuentes: OFAC,UN,EU,FCPA,PACO_DISC,PACO_PENAL,WORLD_BANK (comma-separated)",
    )
    return p.parse_args(argv)


def ensure_dirs(base_dir: Path) -> Dict[str, Path]:
    paths = {
        "base": base_dir,
        "raw": base_dir / "reportes" / "raw",
        "db": base_dir / "reportes" / "analytics.db",
        "reports": base_dir / "reportes",
    }
    paths["raw"].mkdir(parents=True, exist_ok=True)
    paths["reports"].mkdir(parents=True, exist_ok=True)
    return paths


def main(argv: List[str] | None = None) -> int:
    args = parse_args(argv or sys.argv[1:])
    setup_logging(args.log_level)

    base_dir = Path(__file__).resolve().parent
    paths = ensure_dirs(base_dir)

    selected = [s.strip().upper() for s in args.only.split(",") if s.strip()] if args.only else []

    def enabled(name: str) -> bool:
        return (not selected) or (name.upper() in selected)

    db = AnalyticsDB(paths["db"])
    db.init_schema()

    sources_run: List[str] = []
    counts: Dict[str, Any] = {}
    stage_times: Dict[str, float] = {}
    errors: List[Dict[str, Any]] = []

    started_at = utc_now_iso()

   
    run_id = db.create_run(env=args.env, started_at=started_at, sources=[])

    try:
        # OFAC
        if enabled("OFAC"):
            sources_run.append("OFAC")
            raw_dir = paths["raw"] / "ofac"
            raw_dir.mkdir(parents=True, exist_ok=True)
            raw_path = raw_dir / "sdn.xml"

            t = time.time()
            download_ofac_sdn(dest_path=raw_path)
            stage_times["download_ofac_sdn_sec"] = round(time.time() - t, 4)

            t = time.time()
            ofac_raw = parse_ofac_sdn(raw_path)
            stage_times["parse_ofac_sdn_sec"] = round(time.time() - t, 4)
            counts["ofac_parsed"] = len(ofac_raw)

            changed_at = utc_now_iso()

            t = time.time()
            ofac_can = normalize_ofac_records_to_canonical(ofac_raw, fecha_ingesta=changed_at)
            stage_times["normalize_ofac_sec"] = round(time.time() - t, 4)
            counts["ofac_canonical"] = len(ofac_can)

            t = time.time()
            counts["ofac_changes"] = apply_changes_for_source(
                db=db, run_id=run_id, fuente="OFAC", records=ofac_can, changed_at=changed_at
            )
            stage_times["load_and_changes_ofac_sec"] = round(time.time() - t, 4)

        # UN
        if enabled("UN"):
            sources_run.append("UN")
            raw_dir = paths["raw"] / "un"
            raw_dir.mkdir(parents=True, exist_ok=True)
            raw_path = raw_dir / "consolidated.xml"

            t = time.time()
            download_un_consolidated(dest_path=raw_path)
            stage_times["download_un_sec"] = round(time.time() - t, 4)

            t = time.time()
            un_raw = parse_un_consolidated(raw_path)
            stage_times["parse_un_sec"] = round(time.time() - t, 4)
            counts["un_parsed"] = len(un_raw)

            changed_at = utc_now_iso()

            t = time.time()
            un_can = normalize_un_records_to_canonical(un_raw, fecha_ingesta=changed_at)
            stage_times["normalize_un_sec"] = round(time.time() - t, 4)
            counts["un_canonical"] = len(un_can)

            t = time.time()
            counts["un_changes"] = apply_changes_for_source(
                db=db, run_id=run_id, fuente="UN", records=un_can, changed_at=changed_at
            )
            stage_times["load_and_changes_un_sec"] = round(time.time() - t, 4)

        # EU
        if enabled("EU"):
            sources_run.append("EU")
            raw_dir = paths["raw"] / "eu"
            raw_dir.mkdir(parents=True, exist_ok=True)
            raw_path = raw_dir / "eu.xml"

            t = time.time()
            download_eu_sanctions(dest_path=raw_path)
            stage_times["download_eu_sec"] = round(time.time() - t, 4)

            t = time.time()
            eu_raw = parse_eu_sanctions(raw_path)
            stage_times["parse_eu_sec"] = round(time.time() - t, 4)
            counts["eu_parsed"] = len(eu_raw)

            changed_at = utc_now_iso()

            t = time.time()
            eu_can = normalize_eu_records_to_canonical(eu_raw, fecha_ingesta=changed_at)
            stage_times["normalize_eu_sec"] = round(time.time() - t, 4)
            counts["eu_canonical"] = len(eu_can)

            t = time.time()
            counts["eu_changes"] = apply_changes_for_source(
                db=db, run_id=run_id, fuente="EU", records=eu_can, changed_at=changed_at
            )
            stage_times["load_and_changes_eu_sec"] = round(time.time() - t, 4)

        # FCPA
        if enabled("FCPA"):
            sources_run.append("FCPA")
            raw_dir = paths["raw"] / "fcpa"
            raw_dir.mkdir(parents=True, exist_ok=True)
            raw_path = raw_dir / "fcpa.json"

            t = time.time()
            download_fcpa_json(dest_path=raw_path)
            stage_times["download_fcpa_sec"] = round(time.time() - t, 4)

            t = time.time()
            fcpa_raw = parse_fcpa_json(raw_path)
            stage_times["parse_fcpa_sec"] = round(time.time() - t, 4)
            counts["fcpa_parsed"] = len(fcpa_raw)

            changed_at = utc_now_iso()

            t = time.time()
            fcpa_can = normalize_fcpa_records_to_canonical(fcpa_raw, fecha_ingesta=changed_at)
            stage_times["normalize_fcpa_sec"] = round(time.time() - t, 4)
            counts["fcpa_canonical"] = len(fcpa_can)

            t = time.time()
            counts["fcpa_changes"] = apply_changes_for_source(
                db=db, run_id=run_id, fuente="FCPA", records=fcpa_can, changed_at=changed_at
            )
            stage_times["load_and_changes_fcpa_sec"] = round(time.time() - t, 4)
        # ---------------------------
        # PACO DISC
        # ---------------------------
        if enabled("PACO_DISC"):
            sources_run.append("PACO_DISC")
            raw_dir = paths["raw"] / "paco_disc"
            raw_dir.mkdir(parents=True, exist_ok=True)
            raw_path = raw_dir / "antecedentes_SIRI_sanciones_Cleaned.zip"

            t = time.time()
            download_paco_disc_zip(dest_path=raw_path)
            stage_times["download_paco_disc_sec"] = round(time.time() - t, 4)

            t = time.time()
            paco_disc_obj = parse_paco_disc_zip(raw_path)   # ✅ OJO: ahora es un SOLO dict
            stage_times["parse_paco_disc_sec"] = round(time.time() - t, 4)

            # meta para reporte
            paco_disc_meta = {
                "files": [
                    {
                        "name": f.get("name"),
                        "rows": len(f.get("rows", [])),
                    }
                    for f in (paco_disc_obj.get("files") or [])
                ],
                "total_rows": paco_disc_obj.get("total_rows", 0),
            }
            counts["paco_disc_meta"] = paco_disc_meta
            counts["paco_disc_parsed"] = paco_disc_meta["total_rows"]

            t = time.time()
            paco_disc_can = normalize_paco_disc_records_to_canonical(paco_disc_obj, fecha_ingesta=utc_now_iso())
            stage_times["normalize_paco_disc_sec"] = round(time.time() - t, 4)
            counts["paco_disc_canonical"] = len(paco_disc_can)

            t = time.time()
            counts["paco_disc_changes"] = apply_changes_for_source(
                db=db,
                run_id=run_id,
                fuente="PACO_DISC",
                records=paco_disc_can,
                changed_at=utc_now_iso(),
            )
            stage_times["load_and_changes_paco_disc_sec"] = round(time.time() - t, 4)

        # PACO PENAL
        if enabled("PACO_PENAL"):
            sources_run.append("PACO_PENAL")
            raw_dir = paths["raw"] / "paco_penal"
            raw_dir.mkdir(parents=True, exist_ok=True)
            raw_path = raw_dir / "sanciones_penales_FGN.csv"

            t = time.time()
            download_paco_penal_csv(dest_path=raw_path)
            stage_times["download_paco_penal_sec"] = round(time.time() - t, 4)

            t = time.time()
            paco_penal_raw = parse_paco_penal_csv(raw_path)
            stage_times["parse_paco_penal_sec"] = round(time.time() - t, 4)
            counts["paco_penal_parsed"] = len(paco_penal_raw)

            changed_at = utc_now_iso()

            t = time.time()
            paco_penal_can = normalize_paco_penal_records_to_canonical(paco_penal_raw, fecha_ingesta=changed_at)
            stage_times["normalize_paco_penal_sec"] = round(time.time() - t, 4)
            counts["paco_penal_canonical"] = len(paco_penal_can)

            t = time.time()
            counts["paco_penal_changes"] = apply_changes_for_source(
                db=db, run_id=run_id, fuente="PACO_PENAL", records=paco_penal_can, changed_at=changed_at
            )
            stage_times["load_and_changes_paco_penal_sec"] = round(time.time() - t, 4)

        # WORLD BANK
        if enabled("WORLD_BANK"):
            sources_run.append("WORLD_BANK")

            # trae TODO si page_size=0 (recomendado)
            t = time.time()
            wb_raw, wb_meta = scrape_world_bank_debarred_all(timeout_sec=40, page_size=0)
            stage_times["world_bank_scrape_sec"] = round(time.time() - t, 4)
            counts["world_bank_meta"] = wb_meta
            counts["world_bank_parsed"] = len(wb_raw)

            changed_at = utc_now_iso()

            t = time.time()
            wb_can = normalize_world_bank_records_to_canonical(wb_raw, fecha_ingesta=changed_at)
            stage_times["normalize_world_bank_sec"] = round(time.time() - t, 4)
            counts["world_bank_canonical"] = len(wb_can)

            t = time.time()
            counts["world_bank_changes"] = apply_changes_for_source(
                db=db, run_id=run_id, fuente="WORLD_BANK", records=wb_can, changed_at=changed_at
            )
            stage_times["load_and_changes_world_bank_sec"] = round(time.time() - t, 4)

        finished_at = utc_now_iso()
        db.finish_run(run_id=run_id, finished_at=finished_at, status="success")

        report_obj: Dict[str, Any] = {
            "run_id": run_id,
            "env": args.env,
            "started_at": started_at,
            "finished_at": finished_at,
            "sources": sources_run,
            "counts": counts,
            "errors": errors,
            "stage_times_sec": stage_times,
        }

        report_path = paths["reports"] / f"ingestion_report_run_{run_id}.json"
        write_report(report_path, report_obj, db=db)
        log.info("Pipeline finished successfully. Report: %s", report_path)
        return 0

    except Exception as e:
        log.exception("Pipeline failed: %s", e)
        finished_at = utc_now_iso()
        try:
            db.finish_run(run_id=run_id, finished_at=finished_at, status="failed")
        except Exception:
            pass

        report_obj = {
            "run_id": run_id,
            "env": args.env,
            "started_at": started_at,
            "finished_at": finished_at,
            "sources": sources_run,
            "counts": counts,
            "errors": errors + [{"error": str(e)}],
            "stage_times_sec": stage_times,
        }
        report_path = paths["reports"] / f"ingestion_report_run_{run_id}_FAILED.json"
        try:
            write_report(report_path, report_obj, db=db)
        except Exception:
            pass
        return 1


if __name__ == "__main__":
    raise SystemExit(main())