# pipeline/normalizacion/database.py
from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

log = logging.getLogger("db")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _dict_factory(cursor, row):
    return {col[0]: row[idx] for idx, col in enumerate(cursor.description)}


@dataclass
class AnalyticsDB:
    """
    SQLite DB para:
      - runs (metadatos ejecución)
      - sanctions (estado actual consolidado)
      - sanctions_changes (auditoría por corrida)
    """

    db_path: Path

    # -------------------------
    # Core connection
    # -------------------------
    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = _dict_factory
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA temp_store=MEMORY;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    # -------------------------
    # Schema
    # -------------------------
    def init_schema(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS runs (
                    run_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    env TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    finished_at TEXT,
                    status TEXT NOT NULL,
                    sources_json TEXT NOT NULL
                );
                """
            )

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS sanctions (
                    fuente TEXT NOT NULL,
                    source_uid TEXT NOT NULL,
                    id_registro TEXT NOT NULL,
                    tipo_sujeto TEXT NOT NULL,
                    nombres TEXT,
                    apellidos TEXT,
                    aliases_json TEXT,
                    fecha_nacimiento TEXT,
                    nacionalidad_json TEXT,
                    numero_documento TEXT,
                    tipo_sancion TEXT,
                    fecha_sancion TEXT,
                    fecha_vencimiento TEXT,
                    activo INTEGER NOT NULL,
                    fecha_ingesta TEXT NOT NULL,
                    hash_contenido TEXT NOT NULL,
                    last_seen_run_id INTEGER NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (fuente, source_uid)
                );
                """
            )

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS sanctions_changes (
                    change_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id INTEGER NOT NULL,
                    fuente TEXT NOT NULL,
                    source_uid TEXT NOT NULL,
                    change_type TEXT NOT NULL, -- new|modified|unchanged|deleted
                    prev_hash TEXT,
                    new_hash TEXT,
                    changed_at TEXT NOT NULL
                );
                """
            )
            conn.commit()

    # -------------------------
    # runs
    # -------------------------
    def create_run(self, env: str, started_at: str, sources: List[str]) -> int:
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO runs (env, started_at, status, sources_json) VALUES (?,?,?,?)",
                (env, started_at, "running", json.dumps(sources, ensure_ascii=False)),
            )
            conn.commit()
            return int(cur.lastrowid)

    def finish_run(self, run_id: int, finished_at: str, status: str, sources: Optional[List[str]] = None) -> None:
        """
        Guarda finished_at, status, y opcionalmente sources_json.
        """
        with self._connect() as conn:
            if sources is None:
                conn.execute(
                    "UPDATE runs SET finished_at=?, status=? WHERE run_id=?",
                    (finished_at, status, run_id),
                )
            else:
                conn.execute(
                    "UPDATE runs SET finished_at=?, status=?, sources_json=? WHERE run_id=?",
                    (finished_at, status, json.dumps(sources, ensure_ascii=False), run_id),
                )
            conn.commit()

    def get_run(self, run_id: int) -> Dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
            if not row:
                raise RuntimeError(f"run_id not found: {run_id}")
            return row

    # -------------------------
    # Helpers
    # -------------------------
    def get_table_columns(self, table: str) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
        return rows

    def get_first_rows(self, table: str, limit: int = 5) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(f"SELECT * FROM {table} LIMIT ?", (limit,)).fetchall()
        return rows

    def _fetch_existing_hashes(self, fuente: str) -> Dict[str, str]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT source_uid, hash_contenido FROM sanctions WHERE fuente=? AND activo=1",
                (fuente,),
            ).fetchall()
        return {r["source_uid"]: r["hash_contenido"] for r in rows}

    def _chunked(self, items: List[Any], chunk_size: int) -> Iterable[List[Any]]:
        for i in range(0, len(items), chunk_size):
            yield items[i : i + chunk_size]

    # -------------------------
    # Upsert + audit
    # -------------------------
    def upsert_sanctions_and_changes_batch(
        self,
        run_id: int,
        fuente: str,
        records: List[Dict[str, Any]],
        changed_at: Optional[str] = None,
    ) -> Tuple[int, int, int]:
        """
        Inserta/actualiza sanctions (estado actual) y registra new/modified/unchanged en sanctions_changes.
        Retorna (new_count, modified_count, unchanged_count).
        """
        changed_at = changed_at or utc_now_iso()
        existing = self._fetch_existing_hashes(fuente)

        upsert_sql = """
            INSERT INTO sanctions (
                fuente, source_uid, id_registro, tipo_sujeto, nombres, apellidos,
                aliases_json, fecha_nacimiento, nacionalidad_json, numero_documento,
                tipo_sancion, fecha_sancion, fecha_vencimiento, activo,
                fecha_ingesta, hash_contenido, last_seen_run_id, updated_at
            )
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(fuente, source_uid) DO UPDATE SET
                id_registro=excluded.id_registro,
                tipo_sujeto=excluded.tipo_sujeto,
                nombres=excluded.nombres,
                apellidos=excluded.apellidos,
                aliases_json=excluded.aliases_json,
                fecha_nacimiento=excluded.fecha_nacimiento,
                nacionalidad_json=excluded.nacionalidad_json,
                numero_documento=excluded.numero_documento,
                tipo_sancion=excluded.tipo_sancion,
                fecha_sancion=excluded.fecha_sancion,
                fecha_vencimiento=excluded.fecha_vencimiento,
                activo=excluded.activo,
                fecha_ingesta=excluded.fecha_ingesta,
                hash_contenido=excluded.hash_contenido,
                last_seen_run_id=excluded.last_seen_run_id,
                updated_at=excluded.updated_at;
        """

        upsert_params: List[Tuple[Any, ...]] = []
        change_params: List[Tuple[Any, ...]] = []

        new_c = mod_c = unch_c = 0

        for r in records:
            s_uid = str(r.get("source_uid") or "").strip()
            if not s_uid:
                # No permitimos PK vacía
                continue

            # Forzamos requeridos de tabla
            r["fuente"] = fuente
            r["last_seen_run_id"] = run_id
            r["updated_at"] = r.get("updated_at") or changed_at

            new_hash = r["hash_contenido"]
            prev_hash = existing.get(s_uid)

            if prev_hash is None:
                change_type = "new"
                new_c += 1
            elif prev_hash != new_hash:
                change_type = "modified"
                mod_c += 1
            else:
                change_type = "unchanged"
                unch_c += 1

            upsert_params.append(
                (
                    fuente,
                    s_uid,
                    r["id_registro"],
                    r["tipo_sujeto"],
                    r.get("nombres"),
                    r.get("apellidos"),
                    r.get("aliases_json"),
                    r.get("fecha_nacimiento"),
                    r.get("nacionalidad_json"),
                    r.get("numero_documento"),
                    r.get("tipo_sancion"),
                    r.get("fecha_sancion"),
                    r.get("fecha_vencimiento"),
                    int(r.get("activo", 1)),
                    r["fecha_ingesta"],
                    new_hash,
                    run_id,
                    r["updated_at"],
                )
            )

            change_params.append((run_id, fuente, s_uid, change_type, prev_hash, new_hash, changed_at))

        with self._connect() as conn:
            cur = conn.cursor()
            if upsert_params:
                cur.executemany(upsert_sql, upsert_params)

            if change_params:
                cur.executemany(
                    """
                    INSERT INTO sanctions_changes
                      (run_id, fuente, source_uid, change_type, prev_hash, new_hash, changed_at)
                    VALUES (?,?,?,?,?,?,?)
                    """,
                    change_params,
                )

            conn.commit()

        return new_c, mod_c, unch_c

    def mark_deleted_for_source(
        self,
        run_id: int,
        fuente: str,
        current_source_uids: List[str],
        changed_at: Optional[str] = None,
        chunk_size: int = 800,
    ) -> int:
        """
        Marca como deleted (activo=0) registros que estaban activos pero no aparecen en esta corrida.
        Evita "too many SQL variables" usando chunks.
        """
        changed_at = changed_at or utc_now_iso()
        current_set = set([str(x) for x in current_source_uids if str(x).strip()])

        with self._connect() as conn:
            existing_rows = conn.execute(
                "SELECT source_uid, hash_contenido FROM sanctions WHERE fuente=? AND activo=1",
                (fuente,),
            ).fetchall()

        existing_uids = [r["source_uid"] for r in existing_rows]
        existing_hash = {r["source_uid"]: r["hash_contenido"] for r in existing_rows}

        to_delete = [uid for uid in existing_uids if uid not in current_set]
        if not to_delete:
            return 0

        deleted_count = 0
        with self._connect() as conn:
            cur = conn.cursor()

            for chunk in self._chunked(to_delete, chunk_size):
                placeholders = ",".join(["?"] * len(chunk))
                cur.execute(
                    f"""
                    UPDATE sanctions
                    SET activo=0, last_seen_run_id=?, updated_at=?
                    WHERE fuente=? AND activo=1 AND source_uid IN ({placeholders})
                    """,
                    (run_id, changed_at, fuente, *chunk),
                )

                audit_params = [
                    (run_id, fuente, uid, "deleted", existing_hash.get(uid), None, changed_at)
                    for uid in chunk
                ]
                cur.executemany(
                    """
                    INSERT INTO sanctions_changes
                      (run_id, fuente, source_uid, change_type, prev_hash, new_hash, changed_at)
                    VALUES (?,?,?,?,?,?,?)
                    """,
                    audit_params,
                )

                deleted_count += len(chunk)

            conn.commit()

        return deleted_count