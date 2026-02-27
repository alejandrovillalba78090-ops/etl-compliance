# pipeline/normalizacion/change_detection.py
from __future__ import annotations

from typing import Any, Dict, List

from pipeline.normalizacion.database import AnalyticsDB


def apply_changes_for_source(
    db: AnalyticsDB,
    run_id: int,
    fuente: str,
    records: List[Dict[str, Any]],
    changed_at: str,
) -> Dict[str, int]:
    """
    Aplica cambios para una fuente:
      - upsert + auditoría (new/modified/unchanged)
      - mark deleted (activo=0 + auditoría deleted)
    """
    new_c, mod_c, unch_c = db.upsert_sanctions_and_changes_batch(
        run_id=run_id,
        fuente=fuente,
        records=records,
        changed_at=changed_at,
    )

    current_uids = [str(r["source_uid"]) for r in records]
    del_c = db.mark_deleted_for_source(
        run_id=run_id,
        fuente=fuente,
        current_source_uids=current_uids,
        changed_at=changed_at,
    )

    return {
        "new": int(new_c),
        "modified": int(mod_c),
        "unchanged": int(unch_c),
        "deleted": int(del_c),
    }