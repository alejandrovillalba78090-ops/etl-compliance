# generate_terceros.py
from __future__ import annotations

import argparse
import csv
import json
import random
import re
import sqlite3
import unicodedata
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# ----------------------------
# Normalización
# ----------------------------
def clean_text(value: Any) -> Optional[str]:
    if value is None:
        return None
    s = str(value).strip()
    if s == "" or s.lower() == "nan":
        return None
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.upper()
    s = re.sub(r"\s+", " ", s).strip()
    return s or None

def only_letters_and_spaces(s: str) -> str:
    s = re.sub(r"[^A-Z\s]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s

def split_tokens(name: str) -> List[str]:
    name = only_letters_and_spaces(name)
    return [t for t in name.split(" ") if t]

# ----------------------------
# Matching perturbations
# ----------------------------
def typo_one_char(s: str) -> str:
    if not s:
        return s
    chars = list(s)
    idxs = [i for i, c in enumerate(chars) if c.isalnum()]
    if not idxs:
        return s
    i = random.choice(idxs)
    c = chars[i]
    if c.isalpha():
        chars[i] = random.choice([x for x in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" if x != c.upper()])
    elif c.isdigit():
        chars[i] = random.choice([x for x in "0123456789" if x != c])
    return "".join(chars)

def transpose_two_letters(s: str) -> str:
    if not s or len(s) < 2:
        return s
    chars = list(s)
    idxs = [i for i in range(len(chars) - 1) if chars[i].isalpha() and chars[i + 1].isalpha()]
    if not idxs:
        return s
    i = random.choice(idxs)
    chars[i], chars[i + 1] = chars[i + 1], chars[i]
    return "".join(chars)

def pick_first_name_and_last_name(nombres: Optional[str], apellidos: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    n = clean_text(nombres) or ""
    a = clean_text(apellidos) or ""
    n_tokens = split_tokens(n)
    a_tokens = split_tokens(a)
    first_name = n_tokens[0] if n_tokens else None
    first_last = a_tokens[0] if a_tokens else None
    return (first_name, first_last)

# ----------------------------
# DB helpers
# ----------------------------
def db_connect(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    return conn

def fetch_sanctions_name_set(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute("SELECT nombres, apellidos FROM sanctions WHERE activo=1").fetchall()
    s = set()
    for r in rows:
        full = " ".join([x for x in [clean_text(r["nombres"]), clean_text(r["apellidos"])] if x])
        if full:
            s.add(full)
    return s

def fetch_paco_disc_candidates(conn: sqlite3.Connection, limit: int = 250000) -> List[Dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT fuente, source_uid, nombres, apellidos, numero_documento, fecha_nacimiento, nacionalidad_json
        FROM sanctions
        WHERE fuente='PACO_DISC' AND activo=1
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    return [{k: r[k] for k in r.keys()} for r in rows]

# ----------------------------
# Generación sintética robusta (POOL GRANDE)
# ----------------------------
SYLL = ["LA","MA","NA","RA","SA","TA","DA","PA","CA","GA","BA","ZA","LE","ME","NE","RE","SE","TE","DE","PE","CE","GE","BE","ZE","LI","MI","NI","RI","SI","TI","DI","PI","CI","GI","BI","ZI"]
COMP_WORDS = ["SERVICIOS","COMERCIAL","INDUSTRIAL","LOGISTICA","TECH","SOLUCIONES","INVERSIONES","CONSTRUCCIONES","CONSULTORES","DISTRIBUCIONES","IMPORTADORA","EXPORTADORA","HOLDING","GRUPO"]
COMP_SUFFIX = ["SAS","S.A.","LTDA","S.A.S","LLC","INC","GMBH","BV"]
COUNTRIES = ["COLOMBIA","MEXICO","PERU","CHILE","ARGENTINA","ECUADOR","PANAMA","ESPANA","ESTADOS UNIDOS","BRASIL"]

def rand_name_token(min_syll: int = 2, max_syll: int = 4) -> str:
    n = random.randint(min_syll, max_syll)
    return "".join(random.choice(SYLL) for _ in range(n))

def random_person_big() -> Tuple[str, str]:
    # 1-2 nombres, 1-2 apellidos con sílabas => espacio enorme, baja colisión
    n1 = rand_name_token()
    n2 = rand_name_token() if random.random() < 0.45 else ""
    a1 = rand_name_token()
    a2 = rand_name_token() if random.random() < 0.35 else ""
    nombres = clean_text(f"{n1} {n2}".strip()) or f"{n1} {n2}".strip()
    apellidos = clean_text(f"{a1} {a2}".strip()) or f"{a1} {a2}".strip()
    return nombres, apellidos

def random_company_big() -> str:
    w1 = random.choice(COMP_WORDS)
    w2 = random.choice(COMP_WORDS) if random.random() < 0.55 else rand_name_token()
    code = random.randint(10000, 99999)  # evita duplicados
    return clean_text(f"{w1} {w2} {code} {random.choice(COMP_SUFFIX)}") or f"{w1} {w2} {code} {random.choice(COMP_SUFFIX)}"

def choose_tipo_documento(tipo_sujeto: str, numero_documento: Optional[str]) -> str:
    if tipo_sujeto == "PERSONA_JURIDICA":
        return "NIT"
    if numero_documento and numero_documento.isdigit():
        return random.choice(["CC", "CE"])
    return random.choice(["CC", "CE", "PASAPORTE"])

def random_doc(tipo_sujeto: str) -> Optional[str]:
    if tipo_sujeto == "PERSONA_JURIDICA":
        return f"{random.randint(800000000, 999999999)}-{random.randint(0, 9)}"
    return str(random.randint(1000000, 1199999999))

# ----------------------------
# Esquema terceros
# ----------------------------
@dataclass
class Tercero:
    id_tercero: str
    tipo_sujeto: str
    nombres: str
    apellidos: Optional[str]
    fecha_nacimiento: Optional[str]
    nacionalidad: Optional[str]
    numero_documento: Optional[str]
    tipo_documento: str
    pais_residencia: str

# ----------------------------
# CLI
# ----------------------------
def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser()
    p.add_argument("--db", default="reportes/analytics.db")
    p.add_argument("--out-dir", default="data/terceros")
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--total", type=int, default=10000)
    p.add_argument("--matches", type=int, default=800)
    return p.parse_args()

def main() -> int:
    args = parse_args()
    random.seed(args.seed)

    db_path = Path(args.db)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    with db_connect(db_path) as conn:
        sanctions_names = fetch_sanctions_name_set(conn)
        paco = fetch_paco_disc_candidates(conn)

    total = args.total
    matches_n = args.matches
    clean_n = total - matches_n
    if clean_n <= 0:
        raise SystemExit("total debe ser mayor que matches")

    if len(paco) < matches_n:
        raise SystemExit(f"No hay suficientes PACO_DISC activos: tengo {len(paco)} y necesito {matches_n}")

    # Distribución de los 800
    buckets = {"EXACT_NAME": 200, "TYPO": 200, "PARTIAL_NAME": 150, "ALIAS_STYLE": 150, "DOC_NUMBER": 100}
    scale = matches_n / 800.0
    buckets = {k: int(round(v * scale)) for k, v in buckets.items()}
    diff = matches_n - sum(buckets.values())
    keys = list(buckets.keys())
    i = 0
    while diff != 0:
        k = keys[i % len(keys)]
        buckets[k] += 1 if diff > 0 else -1
        diff += -1 if diff > 0 else 1
        i += 1

    terceros: List[Tercero] = []
    manifest: List[Dict[str, Any]] = []

    # -------- 9200 limpios (ROBUSTO) --------
    used_full = set()
    attempts = 0
    max_attempts = clean_n * 80  # suficiente

    while len(terceros) < clean_n and attempts < max_attempts:
        attempts += 1
        tipo = "PERSONA_NATURAL" if random.random() < 0.72 else "PERSONA_JURIDICA"
        if tipo == "PERSONA_NATURAL":
            n, a = random_person_big()
            full = f"{n} {a}".strip()
        else:
            n = random_company_big()
            a = None
            full = n

        if full in sanctions_names:
            continue
        if full in used_full:
            continue

        used_full.add(full)

        nac = random.choice(COUNTRIES)
        pais_res = random.choice(COUNTRIES)
        num_doc = random_doc(tipo)
        tipo_doc = choose_tipo_documento(tipo, num_doc)

        terceros.append(
            Tercero(
                id_tercero=f"T{len(terceros)+1:05d}",
                tipo_sujeto=tipo,
                nombres=n,
                apellidos=a,
                fecha_nacimiento=None,
                nacionalidad=nac,
                numero_documento=num_doc,
                tipo_documento=tipo_doc,
                pais_residencia=pais_res,
            )
        )

    if len(terceros) < clean_n:
        raise SystemExit(
            f"No pude generar {clean_n} limpios. Generé {len(terceros)}. "
            f"Intenta --seed distinto o sube max_attempts."
        )

    # -------- 800 matches desde PACO_DISC --------
    base_rows = random.sample(paco, matches_n)

    def add_match(row: Dict[str, Any], match_type: str, nombres: str, apellidos: Optional[str], numero_documento: Optional[str]) -> None:
        tipo = "PERSONA_NATURAL"
        nac = None
        try:
            nj = json.loads(row.get("nacionalidad_json") or "[]")
            if isinstance(nj, list) and nj:
                nac = clean_text(nj[0])
        except Exception:
            nac = None

        pais_res = nac or "COLOMBIA"
        tipo_doc = choose_tipo_documento(tipo, numero_documento)

        terceros.append(
            Tercero(
                id_tercero=f"T{len(terceros)+1:05d}",
                tipo_sujeto=tipo,
                nombres=nombres,
                apellidos=apellidos,
                fecha_nacimiento=row.get("fecha_nacimiento"),
                nacionalidad=nac,
                numero_documento=numero_documento,
                tipo_documento=tipo_doc,
                pais_residencia=pais_res,
            )
        )
        manifest.append(
            {
                "id_tercero": terceros[-1].id_tercero,
                "match_type": match_type,
                "base_fuente": row.get("fuente"),
                "base_source_uid": row.get("source_uid"),
                "base_nombres": row.get("nombres"),
                "base_apellidos": row.get("apellidos"),
                "base_numero_documento": row.get("numero_documento"),
            }
        )

    cursor = 0
    for match_type, n_items in buckets.items():
        for _ in range(n_items):
            row = base_rows[cursor]
            cursor += 1

            base_n = clean_text(row.get("nombres")) or ""
            base_a = clean_text(row.get("apellidos"))
            base_doc = clean_text(row.get("numero_documento"))

            if match_type == "EXACT_NAME":
                add_match(row, match_type, base_n, base_a, None)

            elif match_type == "TYPO":
                full = " ".join([x for x in [base_n, base_a] if x]).strip()
                full2 = typo_one_char(full) if random.random() < 0.5 else transpose_two_letters(full)
                add_match(row, match_type, clean_text(full2) or full2, None, None)

            elif match_type == "PARTIAL_NAME":
                fn, fl = pick_first_name_and_last_name(base_n, base_a)
                nombres = clean_text(fn) or base_n
                apellidos = clean_text(fl) if fl else None
                add_match(row, match_type, nombres, apellidos, None)

            elif match_type == "ALIAS_STYLE":
                # PACO_DISC no tiene aliases reales -> alias operacional: "APELLIDOS NOMBRES"
                full = " ".join([x for x in [base_a, base_n] if x]).strip() or base_n or "SIN_NOMBRE"
                add_match(row, match_type, clean_text(full) or full, None, None)

            elif match_type == "DOC_NUMBER":
                if base_doc:
                    rn, ra = random_person_big()
                    add_match(row, match_type, rn, ra, base_doc)
                else:
                    add_match(row, "EXACT_NAME_FALLBACK_NO_DOC", base_n, base_a, None)

    if len(terceros) != total:
        raise SystemExit(f"Error: esperaba {total} pero generé {len(terceros)}")

    out_csv = out_dir / "terceros_sinteticos.csv"
    out_manifest = out_dir / "terceros_matches_manifest.json"

    with out_csv.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow([
            "id_tercero","tipo_sujeto","nombres","apellidos","fecha_nacimiento",
            "nacionalidad","numero_documento","tipo_documento","pais_residencia"
        ])
        for t in terceros:
            w.writerow([
                t.id_tercero,
                t.tipo_sujeto,
                t.nombres,
                t.apellidos or "",
                t.fecha_nacimiento or "",
                t.nacionalidad or "",
                t.numero_documento or "",
                t.tipo_documento,
                t.pais_residencia,
            ])

    with out_manifest.open("w", encoding="utf-8") as f:
        json.dump(
            {
                "seed": args.seed,
                "total": total,
                "clean": clean_n,
                "matches": matches_n,
                "bucket_counts": buckets,
                "note": "Los 800 matches se basan en PACO_DISC. 'ALIAS_STYLE' es alias operacional (reordenamiento) porque PACO_DISC no trae aliases_json reales.",
                "matches_manifest": manifest,
            },
            f,
            ensure_ascii=False,
            indent=2,
        )

    print(f"OK: generado {out_csv} y {out_manifest}")
    print("Resumen:", {"total": total, "clean": clean_n, "matches": matches_n, "buckets": buckets})
    return 0

if __name__ == "__main__":
    raise SystemExit(main())