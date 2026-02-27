import hashlib
import json
from typing import Any, Dict


def stable_content_hash(record: Dict[str, Any]) -> str:
    payload = dict(record)
    payload.pop("fecha_ingesta", None)
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()