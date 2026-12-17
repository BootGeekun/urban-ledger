"""Confirm the location of a specific adopted record before attaching area statistics."""

from hashlib import sha256
import re
import subprocess

from .project_context import compact
from .project_prose import plain
from .projects import evidence_bytes


def _document(project, proof, ledger_root, primary, as_of):
    source = project["evidence"][proof["source"]]
    if source["kind"] != "primary":
        raise ValueError("Location must come from a pinned primary document")
    body = evidence_bytes(source, ledger_root, primary, as_of)
    if sha256(body).hexdigest() != source["sha256"]:
        raise ValueError("Location document was edited")
    try:
        # No shell or network. Only parse proof files explicitly selected by the editor.
        text = subprocess.run(["pdftotext", "-layout", "-", "-"], input=body, capture_output=True,
                              timeout=30, check=True).stdout.decode("utf-8")
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError) as error:
        raise ValueError("Cannot extract location from primary PDF with pdftotext") from error
    return compact(text)


def verify_location(project, profile, registry, data, row, ledger_root, primary, as_of):
    code = profile["areaCode"]
    prefecture = code[:2] + "000"
    name = compact(registry["areaName"])
    prefecture_name = compact(registry["prefectureName"])
    ward = registry["geographyType"] == "designated_city_ward"
    parent = registry.get("parent") if ward else None
    short = name.rsplit("市", 1)[-1] if ward else name
    allowed = {prefecture, code, parent} - {None}
    for hints in (data.get("areaCodes", []), row.get("areaCodes", [])):
        if not isinstance(hints, list) or hints and allowed.isdisjoint(hints):
            raise ValueError("Location codes disagree with the project area")
    if (row.get("wardCode", code) != code or compact(row.get("municipality", name)) != name
            or compact(row.get("wardName", short)) != short):
        raise ValueError("Official record and selected municipality disagree")
    if "region" in row:
        location = compact(row["region"]).split("(")[0]
        city = name.removesuffix(short) if ward else name
        if location not in (prefecture_name + city, prefecture_name + name):
            raise ValueError("Certificate municipality does not match")
        if location == prefecture_name + name:
            return
    if ("wardCode" in row or "municipality" in row or code in row.get("areaCodes", [])
            or code in data.get("areaCodes", [])):
        return
    if row.get("location"):
        # A short ward name is unique only within the named city, never nationwide.
        labels = [name] + ([short] if ward and parent in data.get("areaCodes", []) else [])
        addresses = re.split("[・、,〜~]", compact(row["location"]).removeprefix(prefecture_name))
        if not any(address.startswith(label) for label in labels for address in addresses):
            raise ValueError("Record location does not name the selected district")
        return

    # Do not project city-wide announcements onto a ward without corroboration.
    proof = profile["identity"].get("locationEvidence")
    if not proof:
        raise ValueError("Confirm the project's specific location with an additional primary record")
    title = compact(plain(proof["project"]))
    address = compact(plain(proof["address"]))
    if (len(title) < 5 or title not in compact(profile["identity"]["name"])
            or (not address.startswith(name) and not (ward and parent in data.get("areaCodes", [])
                                                      and address.startswith(short)))):
        raise ValueError("Use an official project name and its selected municipality or ward")
    document = _document(project, proof, ledger_root, primary, as_of)
    if address not in document or title not in document:
        raise ValueError("Primary document must contain both the project and the designated address")
