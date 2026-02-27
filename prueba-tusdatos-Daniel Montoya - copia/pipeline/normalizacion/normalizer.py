# pipeline/normalizacion/normalizar.py
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import unicodedata
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

# ============================================================
# Helpers
# ============================================================

UUID_NAMESPACE = uuid.UUID("12345678-1234-5678-1234-567812345678")


def generate_uuid(fuente: str, source_uid: str) -> str:
    return str(uuid.uuid5(UUID_NAMESPACE, f"{fuente}:{source_uid}"))


def _clean(s: Any) -> str:
    if s is None:
        return ""
    return str(s).strip()


def deterministic_source_uid(fuente: str, parts: List[Any]) -> str:
    """
    UID estable y único usando UUIDv5 sobre una key natural.
    """
    key = fuente + "|" + "|".join(_clean(p) for p in parts)
    return str(uuid.uuid5(UUID_NAMESPACE, key))


def clean_text(value: Any) -> str | None:
    if value is None:
        return None

    value = str(value).strip()
    if value == "" or value.lower() == "nan":
        return None

    # quitar tildes
    value = unicodedata.normalize("NFKD", value)
    value = "".join(c for c in value if not unicodedata.combining(c))

    value = value.upper()
    value = re.sub(r"\s+", " ", value)
    return value


def normalize_date_iso(date_str: str | None) -> str | None:
    if not date_str:
        return None

    date_str = date_str.strip()
    if not date_str or date_str.lower() == "nan":
        return None

    # Algunos campos vienen como "YYYY-MM-DDTHH:MM:SS" -> toma solo fecha
    if "T" in date_str and len(date_str) >= 10:
        maybe = date_str[:10]
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", maybe):
            return maybe

    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%d/%m/%Y", "%Y"):
        try:
            return datetime.strptime(date_str, fmt).date().isoformat()
        except Exception:
            continue

    return None


def compute_hash(record: Dict[str, Any]) -> str:
    copy = record.copy()
    copy.pop("fecha_ingesta", None)
    copy.pop("updated_at", None)
    copy.pop("last_seen_run_id", None)

    encoded = json.dumps(copy, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def split_nombre_apellido(full_name: str) -> tuple[str | None, str | None]:
    if not full_name:
        return None, None

    if "," in full_name:
        parts = [p.strip() for p in full_name.split(",", 1)]
        return clean_text(parts[1]), clean_text(parts[0])

    return clean_text(full_name), None


# ============================================================
# OFAC  (ok)
# ============================================================

def normalize_ofac_records_to_canonical(rows: List[Dict[str, Any]], fecha_ingesta: str) -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []

    for r in rows:
        source_uid = str(r.get("uid"))

        tipo = "PERSONA_NATURAL" if r.get("sdnType") == "Individual" else "PERSONA_JURIDICA"
        nombres, apellidos = split_nombre_apellido(r.get("name"))

        if tipo == "PERSONA_JURIDICA":
            nombres = clean_text(r.get("name"))
            apellidos = None

        record = {
            "fuente": "OFAC",
            "source_uid": source_uid,
            "id_registro": generate_uuid("OFAC", source_uid),
            "tipo_sujeto": tipo,
            "nombres": nombres,
            "apellidos": apellidos,
            "aliases_json": json.dumps(r.get("aliases", []), ensure_ascii=False),
            "fecha_nacimiento": normalize_date_iso(r.get("dob")),
            "nacionalidad_json": json.dumps(r.get("countries", []), ensure_ascii=False),
            "numero_documento": r.get("id_number"),
            "tipo_sancion": r.get("program"),
            "fecha_sancion": None,
            "fecha_vencimiento": None,
            "activo": 1,
            "fecha_ingesta": fecha_ingesta,
            "updated_at": fecha_ingesta,
        }

        record["hash_contenido"] = compute_hash(record)
        records.append(record)

    return records


# ============================================================
# UN  ✅ FIX: tu parser devuelve "source_uid", "kind", "full_name", etc.
# ============================================================

def normalize_un_records_to_canonical(rows: List[Dict[str, Any]], fecha_ingesta: str) -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []

    for r in rows:
        raw_uid = r.get("source_uid")
        if raw_uid and str(raw_uid).strip():
            source_uid = str(raw_uid).strip()
        else:
            # fallback estable
            source_uid = deterministic_source_uid(
                "UN",
                [
                    r.get("kind"),
                    r.get("full_name"),
                    r.get("listed_on"),
                    r.get("document_number"),
                    json.dumps(r.get("aliases", []), ensure_ascii=False),
                ],
            )

        kind = (r.get("kind") or "").upper()
        tipo = "PERSONA_NATURAL" if kind == "INDIVIDUAL" else "PERSONA_JURIDICA"

        full_name = clean_text(r.get("full_name"))

        record = {
            "fuente": "UN",
            "source_uid": source_uid,
            "id_registro": generate_uuid("UN", source_uid),
            "tipo_sujeto": tipo,
            "nombres": full_name,
            "apellidos": None,
            "aliases_json": json.dumps(r.get("aliases", []), ensure_ascii=False),
            "fecha_nacimiento": normalize_date_iso(r.get("date_of_birth")),
            "nacionalidad_json": json.dumps(r.get("nationalities", []) or [], ensure_ascii=False),
            "numero_documento": clean_text(r.get("document_number")),
            "tipo_sancion": clean_text(r.get("list_type")) or clean_text(r.get("designation")) or "UN_SANCTION",
            "fecha_sancion": normalize_date_iso(r.get("listed_on")),
            "fecha_vencimiento": None,
            "activo": 1,
            "fecha_ingesta": fecha_ingesta,
            "updated_at": fecha_ingesta,
        }

        record["hash_contenido"] = compute_hash(record)
        records.append(record)

    return records


# ============================================================
# EU ✅ FIX: tu parser devuelve "source_uid", "full_name", "aliases", etc.
# ============================================================

def normalize_eu_records_to_canonical(rows: List[Dict[str, Any]], fecha_ingesta: str) -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []

    for r in rows:
        raw_uid = r.get("source_uid")
        if raw_uid and str(raw_uid).strip():
            source_uid = str(raw_uid).strip()
        else:
            # fallback estable
            source_uid = deterministic_source_uid(
                "EU",
                [
                    r.get("full_name"),
                    r.get("listed_on"),
                    r.get("subject_type_raw"),
                    json.dumps(r.get("aliases", []), ensure_ascii=False),
                ],
            )

        subj = (r.get("subject_type_raw") or "").lower()
        if "person" in subj or "individual" in subj:
            tipo = "PERSONA_NATURAL"
        elif "entity" in subj or "organisation" in subj or "organization" in subj:
            tipo = "PERSONA_JURIDICA"
        else:
            nm = (r.get("full_name") or "").strip()
            tipo = "PERSONA_NATURAL" if 2 <= len(nm.split()) <= 4 else "PERSONA_JURIDICA"

        record = {
            "fuente": "EU",
            "source_uid": source_uid,
            "id_registro": generate_uuid("EU", source_uid),
            "tipo_sujeto": tipo,
            "nombres": clean_text(r.get("full_name")),
            "apellidos": None,
            "aliases_json": json.dumps(r.get("aliases", []) or [], ensure_ascii=False),
            "fecha_nacimiento": normalize_date_iso(r.get("date_of_birth")),
            "nacionalidad_json": json.dumps(r.get("nationalities", []) or [], ensure_ascii=False),
            "numero_documento": clean_text(r.get("document_number")),
            "tipo_sancion": "EU_SANCTION",
            "fecha_sancion": normalize_date_iso(r.get("listed_on")),
            "fecha_vencimiento": None,
            "activo": 1,
            "fecha_ingesta": fecha_ingesta,
            "updated_at": fecha_ingesta,
        }

        record["hash_contenido"] = compute_hash(record)
        records.append(record)

    return records


# ============================================================
# FCPA ✅ FIX: si r.get("id") no existe, fallback estable por hash del raw
# ============================================================

def normalize_fcpa_records_to_canonical(rows: List[Dict[str, Any]], fecha_ingesta: str) -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []

    for r in rows:
        raw_uid = r.get("id")
        if raw_uid and str(raw_uid).strip():
            source_uid = str(raw_uid).strip()
        else:
            source_uid = deterministic_source_uid("FCPA", [json.dumps(r, sort_keys=True, ensure_ascii=False)])

        record = {
            "fuente": "FCPA",
            "source_uid": source_uid,
            "id_registro": generate_uuid("FCPA", source_uid),
            "tipo_sujeto": "PERSONA_JURIDICA",
            "nombres": clean_text(r.get("title")) or clean_text(r.get("displayTitle")) or clean_text(r.get("name")) or "FCPA",
            "apellidos": None,
            "aliases_json": "[]",
            "fecha_nacimiento": None,
            "nacionalidad_json": "[]",
            "numero_documento": None,
            "tipo_sancion": "FCPA_ENFORCEMENT",
            "fecha_sancion": normalize_date_iso(r.get("date") or r.get("file_date") or r.get("published_at")),
            "fecha_vencimiento": None,
            "activo": 1,
            "fecha_ingesta": fecha_ingesta,
            "updated_at": fecha_ingesta,
        }

        record["hash_contenido"] = compute_hash(record)
        records.append(record)

    return records


# ============================================================
# PACO DISCIPLINARIO (tuyo, fix: tipo_sujeto + robustez)
# ============================================================

def _extract_rows_container(obj):
    if obj is None:
        return []
    if isinstance(obj, list):
        return obj
    if isinstance(obj, dict):
        for k in ("rows", "data", "records"):
            if k in obj and isinstance(obj[k], list):
                return obj[k]
        if "files" in obj and isinstance(obj["files"], list) and obj["files"]:
            first = obj["files"][0]
            if isinstance(first, dict):
                for k in ("rows", "data", "records"):
                    if k in first and isinstance(first[k], list):
                        return first[k]
    return []


def normalize_paco_disc_records_to_canonical(raw_obj, fecha_ingesta: str):
    raw_rows = _extract_rows_container(raw_obj)
    if not raw_rows:
        return []

    canonical = []

    for r in raw_rows:
        if not isinstance(r, dict):
            continue

        # 🔥 EXTRAER SOLO DÍGITOS DEL DOCUMENTO
        doc_raw = (r.get("NUMERO_DOCUMENTO") or "").strip()
        doc_digits = "".join(re.findall(r"\d+", doc_raw))

        apellido1 = (r.get("APELLIDO1") or "").strip()
        apellido2 = (r.get("APELLIDO2") or "").strip()
        nombre1 = (r.get("NOMBRE1") or "").strip()
        nombre2 = (r.get("NOMBRE2") or "").strip()

        nombres = clean_text(" ".join([nombre1, nombre2]).strip())
        apellidos = clean_text(" ".join([apellido1, apellido2]).strip())

        tipo_sujeto = "PERSONA_NATURAL"

        source_uid = doc_digits or deterministic_source_uid(
            "PACO_DISC",
            [apellido1, apellido2, nombre1, nombre2, r.get("FECHA_ACTO"), r.get("SANCION")],
        )

        rec = {
            "fuente": "PACO_DISC",
            "source_uid": source_uid,
            "id_registro": generate_uuid("PACO_DISC", source_uid),
            "tipo_sujeto": tipo_sujeto,
            "nombres": nombres,
            "apellidos": apellidos,
            "aliases_json": "[]",
            "fecha_nacimiento": None,
            "nacionalidad_json": json.dumps(["COLOMBIA"], ensure_ascii=False),
            "numero_documento": doc_digits if doc_digits else None,
            "tipo_sancion": clean_text(r.get("SANCION")),
            "fecha_sancion": normalize_date_iso(r.get("FECHA_ACTO")),
            "fecha_vencimiento": None,
            "activo": 1,
            "fecha_ingesta": fecha_ingesta,
            "updated_at": fecha_ingesta,
        }

        rec["hash_contenido"] = compute_hash(rec)
        canonical.append(rec)

    return canonical
# ============================================================
# PACO PENAL (tuyo)
# ============================================================

def normalize_paco_penal_records_to_canonical(rows: list[dict], fecha_ingesta: str) -> list[dict]:
    out: List[Dict[str, Any]] = []

    for r in rows:
        row_id = (r.get("ID") or "").strip()
        dane = (r.get("CODIGO_DANE_MUNICIPIO") or "").strip()
        anio = (r.get("ANIO_ACTUACION") or "").strip()
        articulo = (r.get("ARTICULO") or "").strip()
        capitulo = (r.get("CAPITULO") or "").strip()
        titulo = (r.get("TITULO") or "").strip()
        depto = (r.get("DEPARTAMENTO") or "").strip()
        mpio = (r.get("MPIO") or "").strip()

        source_uid = row_id if row_id else f"{dane}|{anio}|{articulo}|{capitulo}".strip("|")
        nombres = clean_text(titulo)

        aliases = [x for x in [depto, mpio, capitulo] if x]
        aliases_norm = [clean_text(x) for x in aliases if clean_text(x)]
        aliases_json = json.dumps(aliases_norm, ensure_ascii=False)

        rec = {
            "fuente": "PACO_PENAL",
            "source_uid": source_uid,
            "id_registro": generate_uuid("PACO_PENAL", source_uid),
            "tipo_sujeto": "PERSONA_JURIDICA",
            "nombres": nombres,
            "apellidos": None,
            "aliases_json": aliases_json,
            "fecha_nacimiento": None,
            "nacionalidad_json": json.dumps(["COLOMBIA"], ensure_ascii=False),
            "numero_documento": None,
            "tipo_sancion": clean_text(articulo) or clean_text(capitulo) or "PENAL",
            "fecha_sancion": normalize_date_iso(anio),
            "fecha_vencimiento": None,
            "activo": 1,
            "fecha_ingesta": fecha_ingesta,
            "updated_at": fecha_ingesta,
        }

        rec["hash_contenido"] = compute_hash(rec)
        out.append(rec)

    return out


# ============================================================
# WORLD BANK ✅ AJUSTE: (opción 1) usar heurística persona/jurídica + limpiar "*123" al final
# ============================================================

_CORP_TOKENS = {
    "LTD", "LIMITED", "INC", "LLC", "S.A", "SA", "SAS", "GMBH", "SRL", "S.R.L", "CORP", "CO", "CO.", "COMPANY",
    "AG", "BV", "NV", "SPA", "S.P.A", "PTY", "PLC", "LTDA"
}

_PERSON_TOKENS = {
    "MR", "MRS", "MS", "MISS", "DR", "PROF", "ENG", "ING"
}


def _infer_subject_type_from_name(name: str) -> str:
    n = (name or "").strip().upper()
    n = re.sub(r"\s+", " ", n)

    tokens = set(re.split(r"[\s,.\-/]+", n))

    # si tiene token corporativo => jurídica
    if tokens & _CORP_TOKENS:
        return "PERSONA_JURIDICA"

    # si tiene honorífico => natural
    if tokens & _PERSON_TOKENS:
        return "PERSONA_NATURAL"

    # si parece persona con 2-4 palabras => natural
    words = [t for t in tokens if t]
    if 2 <= len(words) <= 4:
        return "PERSONA_NATURAL"

    return "PERSONA_JURIDICA"


def normalize_world_bank_records_to_canonical(raw_rows: List[Dict[str, Any]], fecha_ingesta: str) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []

    for r in raw_rows:
        supp = clean_text(r.get("SUPP_NAME"))
        add = clean_text(r.get("ADD_SUPP_INFO"))

        name = " ".join([x for x in [supp, add] if x]) or clean_text(r.get("SUPPLIER_NAME")) or "WORLD_BANK"

        # 🔥 limpiar sufijo tipo "*356"
        name = re.sub(r"\*\d+$", "", (name or "")).strip()
        name = clean_text(name) or "WORLD_BANK"

        country = clean_text(r.get("COUNTRY_NAME"))
        addr = clean_text(r.get("SUPPLIER_ADDRESS"))

        from_date = normalize_date_iso(r.get("DEBAR_FROM_DATE"))

        status = (r.get("INELIGIBLY_STATUS") or "").strip()
        to_raw = r.get("DEBAR_TO_DATE")
        to_date = None if status.lower() in ("permanent", "ongoing") else normalize_date_iso(str(to_raw) if to_raw is not None else None)

        grounds = clean_text(r.get("DEBAR_REASON"))

        # ✅ tipo sujeto por heurística (arregla MR./DR.)
        tipo_sujeto = _infer_subject_type_from_name(name)

        # UID estable: firma+país+fechas+grounds (+status cuando no hay fecha fin)
        source_uid = deterministic_source_uid(
            "WORLD_BANK",
            [name, country, from_date, (to_date or status), grounds],
        )

        aliases_list = [x for x in [addr] if x]

        rec = {
            "fuente": "WORLD_BANK",
            "source_uid": source_uid,
            "id_registro": generate_uuid("WORLD_BANK", source_uid),
            "tipo_sujeto": tipo_sujeto,
            "nombres": name,
            "apellidos": None,
            "aliases_json": json.dumps(aliases_list, ensure_ascii=False),
            "fecha_nacimiento": None,
            "nacionalidad_json": json.dumps([country] if country else [], ensure_ascii=False),
            "numero_documento": None,
            "tipo_sancion": grounds or "WORLD_BANK_DEBARRED",
            "fecha_sancion": from_date,
            "fecha_vencimiento": to_date,
            "activo": 1,
            "fecha_ingesta": fecha_ingesta,
            "updated_at": fecha_ingesta,
        }

        rec["hash_contenido"] = compute_hash(rec)
        out.append(rec)

    return out