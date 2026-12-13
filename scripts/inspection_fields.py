"""Guard contact details and the serialized form of public inspection notices."""

import json
import re
import unicodedata


CONTACT_DETAILS = re.compile(
    r"https?:\s*//|\bwww\.|[\w.+-]+@[\w-]+(?:\.[\w-]+)+|〒"
    r"|代表(?:取締役|社員|者)|(?:事業主|担当者|設置者|申請者)氏名|(?:^|\s)代表(?:\s|:)"
    r"|(?:電話(?:番号)?|連絡先|携帯電話|メールアドレス|電子メール|所在地|住所|氏名|担当者)\s*:"
    r"|(?<![a-z])(?:tel(?:ephone)?|fax)\s*(?=[:(0-9+])"
    r"|(?<![0-9])(?:0[0-9]{9,10}|(?:\(0[0-9]{1,4}\)[ -]*"
    r"|(?:0[0-9]{1,4}|\+81[ -]*[0-9]{1,4})[ -]+)[0-9]{1,4}[ -]+[0-9]{3,4})(?![0-9])",
    re.IGNORECASE,
)
STREET_ADDRESS = re.compile(
    r"[都道府県市区郡町村][^0-9]{1,24}"
    r"(?:[0-9一二三四五六七八九十]+丁目\s*[0-9一二三四五六七八九十]+"
    r"|[0-9]+\s*(?:番地|番\s*[0-9]+|-\s*[0-9]+))"
)
DASHES = str.maketrans("‐‑‒–—―−ー", "--------")


def has_contact_details(text):
    normalized = unicodedata.normalize("NFKC", text).translate(DASHES)
    return (any(unicodedata.category(character).startswith("C") for character in text)
            or bool(CONTACT_DETAILS.search(normalized) or STREET_ADDRESS.search(normalized)))


def load_inspection(content, filename):
    """Require the collector's own bytes, excluding hidden keys and alternate encodings."""
    if not 0 < len(content) <= 1024 * 1024:
        raise ValueError("Invalid inspection file size")
    record = json.loads(content)
    canonical = (json.dumps(record, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()
    if (content != canonical or not isinstance(record, dict) or not isinstance(record.get("observedAt"), str)
            or filename != record["observedAt"].replace(":", "-") + ".json"):
        raise ValueError("Invalid inspection serialization")
    return record
