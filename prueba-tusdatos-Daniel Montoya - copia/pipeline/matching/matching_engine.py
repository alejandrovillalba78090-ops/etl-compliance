# pipeline/matching/matching_engine.py
from __future__ import annotations

import argparse
import csv
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from rapidfuzz import fuzz, process

from pipeline.normalizacion.database import AnalyticsDB

import re
import unicodedata


# ----------------------------
# Normalización
# ----------------------------
def clean_text(value: Any) -> str:
    if value is None:
        return ""
    s = str(value).strip()
    if not s or s.lower() == "nan":
        return ""
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.upper()
    s = re.sub(r"\s+", " ", s).strip()
    return s


def full_name(tipo_sujeto: str, nombres: str, apellidos: str) -> str:
    n = clean_text(nombres)
    a = clean_text(apellidos)
    if tipo_sujeto == "PERSONA_NATURAL":
        return clean_text(f"{n} {a}".strip()) if a else n
    return n


def parse_json_list(s: Any) -> List[str]:
    if not s:
        return []
    if isinstance(s, list):
        return [clean_text(x) for x in s if clean_text(x)]
    try:
        obj = json.loads(s)
        if isinstance(obj, list):
            return [clean_text(x) for x in obj if clean_text(x)]
    except Exception:
        pass
    return []


def _safe_load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _empty_bins() -> Dict[str, int]:
    return {f"{i/10:.1f}-{(i+1)/10:.1f}": 0 for i in range(0, 10)}


def _bin_add(bins: Dict[str, int], score: float) -> None:
    b = min(int(score * 10), 9)
    bins[f"{b/10:.1f}-{(b+1)/10:.1f}"] += 1


# ----------------------------
# Data models
# ----------------------------
@dataclass
class SanctionRow:
    id_registro: str
    fuente: str
    source_uid: str
    tipo_sujeto: str
    nombres: str
    apellidos: str
    aliases: List[str]
    numero_documento: str

    @property
    def nombre_full(self) -> str:
        return full_name(self.tipo_sujeto, self.nombres, self.apellidos)


@dataclass
class TerceroRow:
    id_tercero: str
    tipo_sujeto: str
    nombres: str
    apellidos: str
    numero_documento: str

    @property
    def nombre_full(self) -> str:
        return full_name(self.tipo_sujeto, self.nombres, self.apellidos)


# ----------------------------
# Carga de datos
# ----------------------------
def load_terceros_csv(path: Path) -> List[TerceroRow]:
    rows: List[TerceroRow] = []
    with path.open("r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        for r in reader:
            rows.append(
                TerceroRow(
                    id_tercero=str(r.get("id_tercero", "")).strip(),
                    tipo_sujeto=str(r.get("tipo_sujeto", "")).strip() or "PERSONA_JURIDICA",
                    nombres=str(r.get("nombres", "")).strip(),
                    apellidos=str(r.get("apellidos", "")).strip(),
                    numero_documento=str(r.get("numero_documento", "")).strip(),
                )
            )
    return rows


def load_sanctions(db: AnalyticsDB) -> List[SanctionRow]:
    with db._connect() as conn:
        data = conn.execute(
            """
            SELECT fuente, source_uid, id_registro, tipo_sujeto, nombres, apellidos, aliases_json, numero_documento
            FROM sanctions
            WHERE activo=1
            """
        ).fetchall()

    out: List[SanctionRow] = []
    for r in data:
        out.append(
            SanctionRow(
                id_registro=str(r["id_registro"]),
                fuente=str(r["fuente"]),
                source_uid=str(r["source_uid"]),
                tipo_sujeto=str(r["tipo_sujeto"]),
                nombres=str(r.get("nombres") or ""),
                apellidos=str(r.get("apellidos") or ""),
                aliases=parse_json_list(r.get("aliases_json")),
                numero_documento=str(r.get("numero_documento") or "").strip(),
            )
        )
    return out


# ----------------------------
# Indexes
# ----------------------------
def build_indexes(sanctions: List[SanctionRow]):
    doc_index: Dict[str, List[int]] = {}
    name_index: Dict[str, List[int]] = {}
    alias_index: Dict[str, List[int]] = {}
    block3_index: Dict[str, List[int]] = {}
    token_index: Dict[str, List[int]] = {}

    def add_token(tok: str, idx: int):
        if tok:
            token_index.setdefault(tok, []).append(idx)

    for i, s in enumerate(sanctions):
        doc = clean_text(s.numero_documento)
        if doc:
            doc_index.setdefault(doc, []).append(i)

        nm = s.nombre_full
        if nm:
            name_index.setdefault(nm, []).append(i)
            key = nm[:3] if len(nm) >= 3 else nm
            if key:
                block3_index.setdefault(key, []).append(i)

            toks = nm.split()
            if toks:
                add_token(toks[0], i)
                add_token(toks[-1], i)

        for a in s.aliases:
            if a:
                alias_index.setdefault(a, []).append(i)
                toks = a.split()
                if toks:
                    add_token(toks[0], i)
                    add_token(toks[-1], i)

    return doc_index, name_index, alias_index, block3_index, token_index


# ----------------------------
# Candidate picking
# ----------------------------
def pick_candidates(
    block3_index: Dict[str, List[int]],
    token_index: Dict[str, List[int]],
    name_norm: str,
) -> List[int]:
    if not name_norm:
        return []

    cand: List[int] = []
    key = name_norm[:3] if len(name_norm) >= 3 else name_norm
    cand.extend(block3_index.get(key, []))

    toks = name_norm.split()
    if toks:
        cand.extend(token_index.get(toks[0], []))
        cand.extend(token_index.get(toks[-1], []))

    seen = set()
    out = []
    for x in cand:
        if x not in seen:
            seen.add(x)
            out.append(x)
    return out


def _match_priority(tipo_match: str) -> int:
    order = {"EXACTO_DOCUMENTO": 4, "EXACTO_NOMBRE": 3, "ALIAS": 2, "FUZZY_NOMBRE": 1}
    return order.get(tipo_match, 0)


def dedupe_best_alert_per_tercero(alerts: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    best: Dict[str, Dict[str, Any]] = {}
    for a in alerts:
        tid = a["id_tercero"]
        if tid not in best:
            best[tid] = a
            continue

        b = best[tid]
        pa = _match_priority(a.get("tipo_match", ""))
        pb = _match_priority(b.get("tipo_match", ""))
        if pa > pb:
            best[tid] = a
        elif pa == pb:
            sa = float(a.get("score_similitud", 0.0) or 0.0)
            sb = float(b.get("score_similitud", 0.0) or 0.0)
            if sa > sb:
                best[tid] = a

    return list(best.values())


# ----------------------------
# Matching core
# ----------------------------
def run_matching(
    terceros: List[TerceroRow],
    sanctions: List[SanctionRow],
    doc_index: Dict[str, List[int]],
    name_index: Dict[str, List[int]],
    alias_index: Dict[str, List[int]],
    block3_index: Dict[str, List[int]],
    token_index: Dict[str, List[int]],
    threshold: float,
    gray_min: float,
    gray_max: float,
    top_k: int,
    stop_after_doc_match: bool,
    min_doc_len: int,
    fallback_pool_limit: int,
    dedupe_output: bool,
    tipo_threshold_nat: Optional[float],
    tipo_threshold_jur: Optional[float],
    scorer_name: str,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:

    alerts: List[Dict[str, Any]] = []

    # bins SOLO para FUZZY (raw y final)
    score_bins_raw = _empty_bins()
    score_bins_final = _empty_bins()

    if scorer_name.lower() == "wratio":
        scorer = fuzz.WRatio
    elif scorer_name.lower() == "token_set_ratio":
        scorer = fuzz.token_set_ratio
    else:
        scorer = fuzz.WRatio

    t0 = time.time()
    total = len(terceros)

    for t in terceros:
        t_doc = clean_text(t.numero_documento)
        t_name = t.nombre_full

        t_thresh = threshold
        if t.tipo_sujeto == "PERSONA_NATURAL" and tipo_threshold_nat is not None:
            t_thresh = tipo_threshold_nat
        if t.tipo_sujeto == "PERSONA_JURIDICA" and tipo_threshold_jur is not None:
            t_thresh = tipo_threshold_jur

        # 1) EXACTO_DOCUMENTO (estricto)
        doc_matched = False
        if t_doc and len(t_doc) >= min_doc_len and t_doc.isdigit() and t_doc in doc_index:
            for idx in doc_index[t_doc]:
                s = sanctions[idx]
                s_doc = clean_text(s.numero_documento)
                if s_doc != t_doc:
                    continue
                alerts.append(
                    {
                        "id_tercero": t.id_tercero,
                        "id_registro": s.id_registro,
                        "fuente": s.fuente,
                        "tipo_match": "EXACTO_DOCUMENTO",
                        "score_similitud": 1.0,
                        "nombre_tercero": t_name,
                        "nombre_lista": s.nombre_full,
                        "requiere_revision": False,
                        "documento_tercero": t_doc,
                        "documento_lista": s_doc,
                    }
                )
                doc_matched = True

        if stop_after_doc_match and doc_matched:
            continue

        # 2) EXACTO_NOMBRE
        if t_name and t_name in name_index:
            for idx in name_index[t_name]:
                s = sanctions[idx]
                alerts.append(
                    {
                        "id_tercero": t.id_tercero,
                        "id_registro": s.id_registro,
                        "fuente": s.fuente,
                        "tipo_match": "EXACTO_NOMBRE",
                        "score_similitud": 1.0,
                        "nombre_tercero": t_name,
                        "nombre_lista": s.nombre_full,
                        "requiere_revision": False,
                        "documento_tercero": t_doc,
                        "documento_lista": clean_text(s.numero_documento),
                    }
                )

        # 3) ALIAS exacto
        if t_name and t_name in alias_index:
            for idx in alias_index[t_name]:
                s = sanctions[idx]
                alerts.append(
                    {
                        "id_tercero": t.id_tercero,
                        "id_registro": s.id_registro,
                        "fuente": s.fuente,
                        "tipo_match": "ALIAS",
                        "score_similitud": 1.0,
                        "nombre_tercero": t_name,
                        "nombre_lista": s.nombre_full,
                        "requiere_revision": False,
                        "documento_tercero": t_doc,
                        "documento_lista": clean_text(s.numero_documento),
                    }
                )

        # 4) FUZZY_NOMBRE
        if t_name:
            cand_ids = pick_candidates(block3_index, token_index, t_name)
            if not cand_ids:
                cand_ids = list(range(min(fallback_pool_limit, len(sanctions))))

            if cand_ids:
                choices: List[str] = []
                meta: List[int] = []
                for i in cand_ids:
                    nm = sanctions[i].nombre_full
                    if nm:
                        choices.append(nm)
                        meta.append(i)

                if choices:
                    results = process.extract(
                        query=t_name,
                        choices=choices,
                        scorer=scorer,
                        limit=top_k,
                    )

                    for _, score100, pos in results:
                        score = float(score100) / 100.0
                        if score < t_thresh:
                            continue

                        s_idx = meta[pos]
                        s = sanctions[s_idx]

                        requiere_revision = (gray_min <= score < gray_max)
                        _bin_add(score_bins_raw, score)

                        alerts.append(
                            {
                                "id_tercero": t.id_tercero,
                                "id_registro": s.id_registro,
                                "fuente": s.fuente,
                                "tipo_match": "FUZZY_NOMBRE",
                                "score_similitud": round(score, 4),
                                "nombre_tercero": t_name,
                                "nombre_lista": s.nombre_full,
                                "requiere_revision": bool(requiere_revision),
                                "documento_tercero": t_doc,
                                "documento_lista": clean_text(s.numero_documento),
                            }
                        )

    # dedupe (si aplica)
    if dedupe_output:
        alerts = dedupe_best_alert_per_tercero(alerts)

    # bins FINAL: recalcular desde las alertas finales (solo fuzzy)
    for a in alerts:
        if a.get("tipo_match") == "FUZZY_NOMBRE":
            try:
                _bin_add(score_bins_final, float(a.get("score_similitud") or 0.0))
            except Exception:
                pass

    elapsed = time.time() - t0
    metrics = {
        "terceros_total": total,
        "alerts_total": len(alerts),
        "elapsed_sec": round(elapsed, 4),
        "terceros_per_sec": round((total / elapsed) if elapsed > 0 else 0.0, 2),
        "score_bins_raw": score_bins_raw,
        "score_bins_final": score_bins_final,
        "threshold": threshold,
        "gray_zone": {"min": gray_min, "max": gray_max},
        "top_k": top_k,
        "stop_after_doc_match": bool(stop_after_doc_match),
        "min_doc_len": int(min_doc_len),
        "fallback_pool_limit": int(fallback_pool_limit),
        "dedupe_output": bool(dedupe_output),
        "tipo_threshold_nat": tipo_threshold_nat,
        "tipo_threshold_jur": tipo_threshold_jur,
        "scorer": scorer_name,
        "note_bins": "score_bins_raw cuenta fuzzy antes de dedupe; score_bins_final cuenta fuzzy después de dedupe (consistente con alerts_total).",
    }
    return alerts, metrics


# ----------------------------
# Ground truth / evaluación
# ----------------------------
def load_ground_truth_csv(path: Path) -> Dict[str, str]:
    gt: Dict[str, str] = {}
    with path.open("r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        for r in reader:
            tid = str(r.get("id_tercero", "")).strip()
            sid = str(r.get("id_registro_esperado", "")).strip()
            if tid and sid:
                gt[tid] = sid
    return gt


def load_ground_truth_from_manifest(db: AnalyticsDB, manifest_path: Path) -> Dict[str, str]:
    m = _safe_load_json(manifest_path)
    planted = m.get("matches_manifest", []) if isinstance(m, dict) else []
    if not planted:
        return {}

    gt: Dict[str, str] = {}
    with db._connect() as conn:
        for item in planted:
            tid = str(item.get("id_tercero", "")).strip()
            fuente = str(item.get("base_fuente", "")).strip()
            suid = str(item.get("base_source_uid", "")).strip()
            if not (tid and fuente and suid):
                continue
            row = conn.execute(
                """
                SELECT id_registro
                FROM sanctions
                WHERE fuente=? AND source_uid=?
                LIMIT 1
                """,
                (fuente, suid),
            ).fetchone()
            if row and row["id_registro"]:
                gt[tid] = str(row["id_registro"])
    return gt


def compute_precision_recall(alerts: List[Dict[str, Any]], gt: Dict[str, str]) -> Dict[str, Any]:
    if not gt:
        return {}

    alerts_by_tercero: Dict[str, List[str]] = {}
    for a in alerts:
        alerts_by_tercero.setdefault(a["id_tercero"], []).append(a["id_registro"])

    tp = 0
    for tid, expected in gt.items():
        if expected in alerts_by_tercero.get(tid, []):
            tp += 1

    total_alerts = len(alerts)
    planted = len(gt)

    precision = tp / total_alerts if total_alerts else 0.0
    recall = tp / planted if planted else 0.0
    fp_est = max(total_alerts - tp, 0)
    fn = max(planted - tp, 0)

    return {
        "planted_total": planted,
        "true_positives": tp,
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "false_positives_est": fp_est,
        "false_negatives": fn,
        "note": "Validación por id_registro esperado (manifest -> sanctions).",
    }


# ----------------------------
# Output
# ----------------------------
def write_alerts_csv(path: Path, alerts: List[Dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    cols = [
        "id_tercero",
        "id_registro",
        "fuente",
        "tipo_match",
        "score_similitud",
        "nombre_tercero",
        "nombre_lista",
        "requiere_revision",
        "documento_tercero",
        "documento_lista",
    ]
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for a in alerts:
            w.writerow({k: a.get(k) for k in cols})


def write_metrics_json(path: Path, metrics: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")


# ----------------------------
# CLI
# ----------------------------
def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser()
    p.add_argument("--db", required=True, help="Ruta a analytics.db")
    p.add_argument("--terceros", required=True, help="CSV de terceros (Parte 2)")
    p.add_argument("--out-alerts", default="reportes/matching_alerts.csv")
    p.add_argument("--out-metrics", default="reportes/matching_metrics.json")

    p.add_argument("--threshold", type=float, default=0.88)
    p.add_argument("--gray-min", type=float, default=0.84)
    p.add_argument("--gray-max", type=float, default=0.90)
    p.add_argument("--top-k", type=int, default=5)

    p.add_argument("--stop-after-doc-match", action="store_true")
    p.add_argument("--min-doc-len", type=int, default=5)
    p.add_argument("--fallback-pool-limit", type=int, default=8000)

    p.add_argument("--dedupe-output", action="store_true")
    p.add_argument("--threshold-natural", type=float, default=None)
    p.add_argument("--threshold-juridica", type=float, default=None)

    p.add_argument("--scorer", default="wratio", choices=["wratio", "token_set_ratio"])

    p.add_argument("--ground-truth", default="")
    p.add_argument("--ground-truth-manifest", default="")

    return p.parse_args(argv)


def main() -> int:
    args = parse_args()
    db = AnalyticsDB(Path(args.db))

    terceros = load_terceros_csv(Path(args.terceros))
    sanctions = load_sanctions(db)

    doc_index, name_index, alias_index, block3_index, token_index = build_indexes(sanctions)

    alerts, metrics = run_matching(
        terceros=terceros,
        sanctions=sanctions,
        doc_index=doc_index,
        name_index=name_index,
        alias_index=alias_index,
        block3_index=block3_index,
        token_index=token_index,
        threshold=args.threshold,
        gray_min=args.gray_min,
        gray_max=args.gray_max,
        top_k=args.top_k,
        stop_after_doc_match=bool(args.stop_after_doc_match),
        min_doc_len=int(args.min_doc_len),
        fallback_pool_limit=int(args.fallback_pool_limit),
        dedupe_output=bool(args.dedupe_output),
        tipo_threshold_nat=args.threshold_natural,
        tipo_threshold_jur=args.threshold_juridica,
        scorer_name=args.scorer,
    )

    gt: Dict[str, str] = {}
    if args.ground_truth_manifest:
        gt = load_ground_truth_from_manifest(db, Path(args.ground_truth_manifest))
    elif args.ground_truth:
        gt = load_ground_truth_csv(Path(args.ground_truth))

    if gt:
        metrics["precision_recall"] = compute_precision_recall(alerts, gt)

    write_alerts_csv(Path(args.out_alerts), alerts)
    write_metrics_json(Path(args.out_metrics), metrics)

    print(f"[OK] alerts={len(alerts)} -> {args.out_alerts}")
    print(f"[OK] metrics -> {args.out_metrics}")
    if metrics.get("precision_recall"):
        print("[OK] precision/recall:", metrics["precision_recall"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())