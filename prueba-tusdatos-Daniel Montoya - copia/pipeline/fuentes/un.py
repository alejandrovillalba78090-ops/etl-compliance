import logging
import time
import urllib.request
import urllib.error
from pathlib import Path
from typing import Any, Dict, List, Optional
import xml.etree.ElementTree as ET

log = logging.getLogger("fuentes.un")

UN_CONSOLIDATED_URL = "https://scsanctions.un.org/resources/xml/en/consolidated.xml"
USER_AGENT = "Mozilla/5.0 (sanctions-etl/1.0; +python urllib)"


def _http_get(url: str, timeout_sec: int = 30) -> bytes:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "*/*"},
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
        return resp.read()


def download_un_consolidated(dest_path: Path, max_retries: int = 4, timeout_sec: int = 30) -> None:
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    last_err: Optional[Exception] = None

    for attempt in range(1, max_retries + 1):
        try:
            log.info("Downloading UN Consolidated List from %s (attempt %d/%d)...", UN_CONSOLIDATED_URL, attempt, max_retries)
            data = _http_get(UN_CONSOLIDATED_URL, timeout_sec=timeout_sec)

            if not data.strip().startswith(b"<"):
                raise RuntimeError("Downloaded content does not look like XML.")

            dest_path.write_bytes(data)
            log.info("Saved UN consolidated.xml to %s (%d bytes)", dest_path, len(data))
            return

        except urllib.error.HTTPError as e:
            last_err = e
            sleep_s = min(2 ** attempt, 20)
            log.warning("Download failed: %s. Retrying in %ds...", e, sleep_s)
            time.sleep(sleep_s)

        except Exception as e:
            last_err = e
            sleep_s = min(2 ** attempt, 20)
            log.warning("Download failed: %s. Retrying in %ds...", e, sleep_s)
            time.sleep(sleep_s)

    raise RuntimeError(f"Failed to download UN consolidated.xml after {max_retries} attempts: {last_err}")


def _detect_namespace(root: ET.Element) -> Optional[str]:
    if root.tag.startswith("{") and "}" in root.tag:
        return root.tag[1:].split("}", 1)[0]
    return None


def _find_text(elem: ET.Element, tag: str, ns: Optional[Dict[str, str]] = None) -> Optional[str]:
    child = elem.find(f".//ns:{tag}", ns) if ns else elem.find(f".//{tag}")
    if child is None or child.text is None:
        return None
    t = child.text.strip()
    return t or None


def _find_all(elem: ET.Element, path: str, ns: Optional[Dict[str, str]] = None) -> List[ET.Element]:
    return elem.findall(path, ns) if ns else elem.findall(path.replace("ns:", ""))


def parse_un_consolidated(xml_path: Path) -> List[Dict[str, Any]]:
    """
    Parse del XML consolidado de ONU.
    Devuelve una lista de registros "raw" con fields estándar para normalización:
      - kind: "INDIVIDUAL" | "ENTITY"
      - source_uid: DATAID (o fallback)
      - full_name
      - aliases: [..]
      - nationalities: [..]
      - date_of_birth
      - document_number
      - listed_on
      - list_type / designation / comments
    """
    log.info("Parsing UN consolidated XML: %s", xml_path)

    tree = ET.parse(str(xml_path))
    root = tree.getroot()

    ns_uri = _detect_namespace(root)
    ns = {"ns": ns_uri} if ns_uri else None

    # Estructura típica:
    # CONSOLIDATED_LIST / INDIVIDUALS / INDIVIDUAL
    # CONSOLIDATED_LIST / ENTITIES / ENTITY
    individuals = root.findall(".//ns:INDIVIDUAL", ns) if ns else root.findall(".//INDIVIDUAL")
    entities = root.findall(".//ns:ENTITY", ns) if ns else root.findall(".//ENTITY")

    out: List[Dict[str, Any]] = []

    # -------- INDIVIDUALS --------
    for ind in individuals:
        dataid = _find_text(ind, "DATAID", ns) or _find_text(ind, "REFERENCE_NUMBER", ns) or None

        # Nombre: en ONU suele venir en FIRST_NAME/SECOND_NAME/THIRD_NAME/FOURTH_NAME
        parts = [
            _find_text(ind, "FIRST_NAME", ns),
            _find_text(ind, "SECOND_NAME", ns),
            _find_text(ind, "THIRD_NAME", ns),
            _find_text(ind, "FOURTH_NAME", ns),
        ]
        full_name = " ".join([p for p in parts if p])

        # aliases
        aliases: List[str] = []
        alias_nodes = ind.findall(".//ns:INDIVIDUAL_ALIAS", ns) if ns else ind.findall(".//INDIVIDUAL_ALIAS")
        for a in alias_nodes:
            an = _find_text(a, "ALIAS_NAME", ns)
            if an:
                aliases.append(an)

        # nationality: NATIONALITY/VALUE (puede repetir)
        nationalities: List[str] = []
        nat_nodes = ind.findall(".//ns:NATIONALITY/ns:VALUE", ns) if ns else ind.findall(".//NATIONALITY/VALUE")
        for n in nat_nodes:
            if n.text and n.text.strip():
                nationalities.append(n.text.strip())

        # dob (puede estar como DATE o YEAR)
        dob = None
        dob_date = _find_text(ind, "DATE_OF_BIRTH", ns)  # algunos formatos
        if dob_date:
            dob = dob_date
        else:
            dob_nodes = ind.findall(".//ns:INDIVIDUAL_DATE_OF_BIRTH", ns) if ns else ind.findall(".//INDIVIDUAL_DATE_OF_BIRTH")
            for dn in dob_nodes:
                d = _find_text(dn, "DATE", ns) or _find_text(dn, "YEAR", ns)
                if d:
                    dob = d
                    break

        # documento (INDIVIDUAL_DOCUMENT/NUMBER)
        doc_num = None
        doc_nodes = ind.findall(".//ns:INDIVIDUAL_DOCUMENT", ns) if ns else ind.findall(".//INDIVIDUAL_DOCUMENT")
        for dn in doc_nodes:
            num = _find_text(dn, "NUMBER", ns)
            if num:
                doc_num = num
                break

        listed_on = _find_text(ind, "LISTED_ON", ns)
        list_type = _find_text(ind, "UN_LIST_TYPE", ns)
        designation = _find_text(ind, "DESIGNATION", ns)
        comments = _find_text(ind, "COMMENTS1", ns)

        out.append(
            {
                "kind": "INDIVIDUAL",
                "source_uid": dataid,
                "full_name": full_name or _find_text(ind, "NAME_ORIGINAL_SCRIPT", ns),
                "aliases": aliases,
                "nationalities": nationalities,
                "date_of_birth": dob,
                "document_number": doc_num,
                "listed_on": listed_on,
                "list_type": list_type,
                "designation": designation,
                "comments": comments,
            }
        )

    # -------- ENTITIES --------
    for ent in entities:
        dataid = _find_text(ent, "DATAID", ns) or _find_text(ent, "REFERENCE_NUMBER", ns) or None
        name = _find_text(ent, "FIRST_NAME", ns) or _find_text(ent, "NAME", ns)

        aliases: List[str] = []
        alias_nodes = ent.findall(".//ns:ENTITY_ALIAS", ns) if ns else ent.findall(".//ENTITY_ALIAS")
        for a in alias_nodes:
            an = _find_text(a, "ALIAS_NAME", ns)
            if an:
                aliases.append(an)

        listed_on = _find_text(ent, "LISTED_ON", ns)
        list_type = _find_text(ent, "UN_LIST_TYPE", ns)
        comments = _find_text(ent, "COMMENTS1", ns)

        out.append(
            {
                "kind": "ENTITY",
                "source_uid": dataid,
                "full_name": name,
                "aliases": aliases,
                "nationalities": [],  
                "date_of_birth": None,
                "document_number": None,
                "listed_on": listed_on,
                "list_type": list_type,
                "designation": None,
                "comments": comments,
            }
        )

    log.info("Parsed %d UN entries (individuals=%d, entities=%d, namespace=%s)", len(out), len(individuals), len(entities), ns_uri or "none")
    return out