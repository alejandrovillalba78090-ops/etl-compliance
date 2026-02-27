import logging
import time
import urllib.request
import urllib.error
from pathlib import Path
from typing import Any, Dict, List, Optional
import ssl
import xml.etree.ElementTree as ET

log = logging.getLogger("fuentes.eu")

EU_URLS = [
    # UE suele requerir token; sin token puede dar 403
    "https://webgate.ec.europa.eu/fsd/fsf/public/files/xmlFullSanctionsList_1_1/content?token=dG9rZW4tMjAxNw",
    "https://webgate.ec.europa.eu/fsd/fsf/public/files/xmlFullSanctionsList_1_1/content",
]

USER_AGENT = "Mozilla/5.0 (sanctions-etl/1.0; +python urllib)"


def _http_get(url: str, timeout_sec: int = 60) -> bytes:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/xml,text/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9,es;q=0.8",
            "Connection": "close",
        },
        method="GET",
    )
    ctx = ssl.create_default_context()
    with urllib.request.urlopen(req, timeout=timeout_sec, context=ctx) as resp:
        return resp.read()


def download_eu_sanctions(dest_path: Path, max_retries: int = 4, timeout_sec: int = 60) -> None:
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    last_err: Optional[Exception] = None

    for url in EU_URLS:
        for attempt in range(1, max_retries + 1):
            try:
                log.info("Downloading EU Financial Sanctions from %s (attempt %d/%d)...", url, attempt, max_retries)
                data = _http_get(url, timeout_sec=timeout_sec)

                head = data.lstrip()[:300].lower()
                if not data.strip().startswith(b"<") or b"<html" in head:
                    raise RuntimeError("Downloaded content does not look like XML (possibly an error page).")

                dest_path.write_bytes(data)
                log.info("Saved EU sanctions XML to %s (%d bytes)", dest_path, len(data))
                return

            except urllib.error.HTTPError as e:
                last_err = e
                if e.code in (403, 404):
                    log.warning("HTTP %s for %s. Trying next URL...", e.code, url)
                    break
                sleep_s = min(2 ** attempt, 20)
                log.warning("Download failed: %s. Retrying in %ds...", e, sleep_s)
                time.sleep(sleep_s)

            except Exception as e:
                last_err = e
                sleep_s = min(2 ** attempt, 20)
                log.warning("Download failed: %s. Retrying in %ds...", e, sleep_s)
                time.sleep(sleep_s)

        log.info("Moving to next candidate URL...")

    raise RuntimeError(f"Failed to download EU sanctions XML from all candidate URLs. Last error: {last_err}")


def _local(tag: str) -> str:
    if tag.startswith("{") and "}" in tag:
        return tag.split("}", 1)[1]
    return tag


def _iter_by_local(root: ET.Element, localname: str) -> List[ET.Element]:
    return [e for e in root.iter() if _local(e.tag) == localname]


def _first_text(elem: ET.Element, localname: str) -> Optional[str]:
    for e in elem.iter():
        if _local(e.tag) == localname and e.text and e.text.strip():
            return e.text.strip()
    return None


def _all_texts(elem: ET.Element, localname: str) -> List[str]:
    out: List[str] = []
    for e in elem.iter():
        if _local(e.tag) == localname and e.text and e.text.strip():
            out.append(e.text.strip())
    return out


def parse_eu_sanctions(xml_path: Path) -> List[Dict[str, Any]]:
    log.info("Parsing EU sanctions XML: %s", xml_path)

    tree = ET.parse(str(xml_path))
    root = tree.getroot()

    entities = _iter_by_local(root, "sanctionEntity")
    if not entities:
        entities = _iter_by_local(root, "entity")

    out: List[Dict[str, Any]] = []

    for ent in entities:
        subject_type = _first_text(ent, "subjectType") or _first_text(ent, "subjectCategory")

        name_alias_nodes = [e for e in ent.iter() if _local(e.tag) in ("nameAlias", "NameAlias")]
        names: List[str] = []
        for na in name_alias_nodes:
            w = na.attrib.get("wholeName") or na.attrib.get("name")
            if w and w.strip():
                names.append(w.strip())
            elif na.text and na.text.strip():
                names.append(na.text.strip())

        full_name = names[0] if names else (_first_text(ent, "name") or _first_text(ent, "remark"))
        aliases = names[1:] if len(names) > 1 else []

        listed_on = (
            _first_text(ent, "listingDate")
            or _first_text(ent, "publicationDate")
            or _first_text(ent, "regulationEntryIntoForceDate")
        )

        # SOURCE_UID ESTABLE: nunca UUID random
        logical_id = _first_text(ent, "logicalId") or _first_text(ent, "euReferenceNumber") or _first_text(ent, "id")
        if not logical_id:
            base = "|".join([(full_name or "").strip(), (listed_on or "").strip(), (subject_type or "").strip()]).strip()
            logical_id = f"EU_FALLBACK:{base}" if base else "EU_FALLBACK:EMPTY"

        nationalities: List[str] = []
        for key in ("citizenship", "nationality", "countryDescription", "country", "placeOfBirthCountry"):
            nationalities.extend(_all_texts(ent, key))
        seen = set()
        nationalities = [x for x in nationalities if not (x in seen or seen.add(x))]

        doc_num = (
            _first_text(ent, "identificationNumber")
            or _first_text(ent, "passportNumber")
            or _first_text(ent, "idNumber")
        )

        reason = _first_text(ent, "remark") or _first_text(ent, "regulationSummary")

        out.append(
            {
                "source_uid": str(logical_id),
                "subject_type_raw": subject_type,
                "full_name": full_name,
                "aliases": aliases,
                "nationalities": nationalities,
                "date_of_birth": _first_text(ent, "birthdate") or _first_text(ent, "dateOfBirth"),
                "document_number": doc_num,
                "listed_on": listed_on,
                "reason": reason,
            }
        )

    log.info("Parsed %d EU entries", len(out))
    return out