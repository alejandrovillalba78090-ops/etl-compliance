import logging
import time
import urllib.request
import urllib.error
from pathlib import Path
from typing import Any, Dict, List, Optional
import xml.etree.ElementTree as ET

log = logging.getLogger("fuentes.ofac")

OFAC_SDN_URLS = [
    "https://sanctionslistservice.ofac.treas.gov/api/PublicationPreview/exports/sdn.xml",
    "https://sanctionslistservice.ofac.treas.gov/api/PublicationPreview/exports/SDN.xml",
    "https://ofac.treasury.gov/downloads/sdn.xml",
    "https://ofac.treasury.gov/downloads/SDN.xml"
]


def _http_get(url: str, timeout_sec: int = 30) -> bytes:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (sanctions-etl/1.0; +python urllib)",
            "Accept": "*/*",
        },
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
        return resp.read()


def download_ofac_sdn(dest_path: Path, max_retries: int = 4, timeout_sec: int = 30) -> None:
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    last_err: Optional[Exception] = None

    for url in OFAC_SDN_URLS:
        for attempt in range(1, max_retries + 1):
            try:
                log.info("Downloading OFAC SDN from %s (attempt %d/%d)...", url, attempt, max_retries)
                data = _http_get(url, timeout_sec=timeout_sec)

                if not data.strip().startswith(b"<"):
                    raise RuntimeError("Downloaded content does not look like XML.")

                dest_path.write_bytes(data)
                log.info("Saved OFAC SDN to %s (%d bytes) from %s", dest_path, len(data), url)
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

    raise RuntimeError(f"Failed to download OFAC SDN from all candidate URLs. Last error: {last_err}")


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


def parse_ofac_sdn(xml_path: Path) -> List[Dict[str, Any]]:
    log.info("Parsing OFAC SDN XML: %s", xml_path)

    tree = ET.parse(str(xml_path))
    root = tree.getroot()

    ns_uri = _detect_namespace(root)
    ns = {"ns": ns_uri} if ns_uri else None

    entries = root.findall(".//ns:sdnEntry", ns) if ns else root.findall(".//sdnEntry")

    out: List[Dict[str, Any]] = []
    for e in entries:
        uid = _find_text(e, "uid", ns)
        first_name = _find_text(e, "firstName", ns)
        last_name = _find_text(e, "lastName", ns)
        sdn_type = _find_text(e, "sdnType", ns)

        full_name = f"{last_name}, {first_name}" if (first_name and last_name) else (last_name or first_name)

        aliases: List[str] = []
        aka_nodes = e.findall(".//ns:akaList/ns:aka", ns) if ns else e.findall(".//akaList/aka")
        for aka in aka_nodes:
            aka_first = _find_text(aka, "firstName", ns)
            aka_last = _find_text(aka, "lastName", ns)
            alias = f"{aka_last}, {aka_first}" if (aka_first and aka_last) else (aka_last or aka_first)
            if alias:
                aliases.append(alias)

        # Countries from addressList (más consistente en este export)
        countries: List[str] = []
        addr_nodes = e.findall(".//ns:addressList/ns:address", ns) if ns else e.findall(".//addressList/address")
        for addr in addr_nodes:
            c = _find_text(addr, "country", ns)
            if c:
                countries.append(c)

        # Fallback nationalityList (si existe)
        nat_nodes = e.findall(".//ns:nationalityList/ns:nationality", ns) if ns else e.findall(".//nationalityList/nationality")
        for n in nat_nodes:
            c = _find_text(n, "country", ns)
            if c:
                countries.append(c)

        seen = set()
        countries = [x for x in countries if not (x in seen or seen.add(x))]

        dob = e.find(".//ns:dateOfBirthList/ns:dateOfBirthItem/ns:dateOfBirth", ns) if ns else e.find(".//dateOfBirthList/dateOfBirthItem/dateOfBirth")
        date_of_birth = dob.text.strip() if (dob is not None and dob.text) else None

        document_number = None
        id_nodes = e.findall(".//ns:idList/ns:id", ns) if ns else e.findall(".//idList/id")
        for id_elem in id_nodes:
            num = _find_text(id_elem, "idNumber", ns)
            if num:
                document_number = num
                break

        prog = e.find(".//ns:programList/ns:program", ns) if ns else e.find(".//programList/program")
        program = prog.text.strip() if (prog is not None and prog.text) else None

        date_listed = _find_text(e, "dateListed", ns)
        date_expired = _find_text(e, "dateExpired", ns)

        out.append(
            {
                "uid": uid,
                "sdn_type": sdn_type,
                "full_name": full_name,
                "aliases": aliases,
                "countries": countries,
                "date_of_birth": date_of_birth,
                "document_number": document_number,
                "program": program,
                "date_listed": date_listed,
                "date_expired": date_expired,
            }
        )

    log.info("Parsed %d OFAC entries (namespace=%s)", len(out), ns_uri or "none")
    return out