"""Build comparison templates and reproduce their evidence before private analysis."""
from functools import cached_property
import json

from . import childcare, market
from .sources import ALL_INPUTS, DATASET, FAMILY, KINKI, MONTHLY, Sources, area_code
from insights.inputs import check_manifest, digest, read_checked, regions
from insights.model import source_url


class ChangedInputs(ValueError):
    """The previous edition is still readable but should not justify a new paid request."""


def template_only(page):
    # The initial paid review covers cities and Tokyo special wards, not towns/villages.
    return page["scope"] == "municipality" and page["areaName"].endswith(("町", "村"))


def read_withdrawals(path, *, prefectures):
    """Require both registers, even when empty. A missing file must not reinstate a reading."""
    def unique_fields(pairs):
        fields = dict(pairs)
        if len(fields) != len(pairs):
            raise ValueError("Duplicate withdrawal register fields")
        return fields

    if path.is_symlink() or path.parent.is_symlink() or path.parent.parent.is_symlink():
        raise ValueError("Unexpected withdrawal register link")
    data = json.loads(path.read_bytes(), object_pairs_hook=unique_fields)
    codes = data.get("withdrawn") if isinstance(data, dict) else None
    if (not isinstance(codes, list) or type(data.get("schemaVersion")) is not int
            or data != {"schemaVersion": 1, "withdrawn": codes}
            or not all(isinstance(c, str) and area_code(c) == c and c.endswith("000") == prefectures for c in codes)
            or sorted(set(codes)) != codes):
        raise ValueError(f"Invalid withdrawal register: {path}")
    return codes


def read_manifest(root):
    path = root / DATASET / "current.json"
    if path.is_symlink() or path.parent.is_symlink() or root.is_symlink():
        raise ValueError("Unexpected comparison manifest link")
    manifest = json.loads(path.read_bytes())
    check_manifest(DATASET, manifest)
    withdrawn = manifest.get("withdrawn")
    if (manifest["schemaVersion"] != 1 or not isinstance(withdrawn, list)
            or not (manifest["areas"] or withdrawn)
            or not all(isinstance(k, str) and area_code(k) == k for k in withdrawn)
            or withdrawn != sorted(set(withdrawn)) or set(withdrawn).intersection(manifest["areas"])
            or not all(area_code(k) == k for k in manifest["areas"])):
        raise ValueError("Invalid comparison manifest")
    return manifest


class Comparisons(Sources):
    @cached_property
    def cities(self):
        return regions(self, include_towns=True)

    @cached_property
    def withdrawn(self):
        reference = self.root.parent / "reference"
        municipal = read_withdrawals(reference / "regional-insights/withdrawals.json", prefectures=False)
        prefectures = read_withdrawals(reference / DATASET / "withdrawals.json", prefectures=True)
        return sorted(municipal + prefectures)

    def fully_withdrawn(self):
        """Do not mistake missing inputs for an editorial recall of the previous release."""
        if not self.withdrawn or not (self.root / DATASET / "current.json").is_file():
            return False
        # Once all pages are removed, the retained register lets verification
        # reproduce that release without a prior checkout or an empty Git folder.
        previous = self.release["areas"] or self.release["withdrawn"]
        return set(previous).issubset(self.withdrawn)

    def template(self, code):
        if code in self.withdrawn:
            return None
        if code.endswith("000"):
            return market.comparison(self, code)
        if code not in self.cities:
            return None
        return childcare.comparison(self, self.cities[code])

    def templates(self):
        for code in sorted(self.cities.keys() | market.MARKETS.keys()):
            document = self.template(code)
            if document:
                yield document

    def metadata(self):
        headers = {k: self.manifest(k) for k in ALL_INPUTS}
        credits, terms = {}, {}
        for k, item in headers.items():
            if k == FAMILY:
                sources = [s for s in item["sources"] if s["id"].startswith("childcare-")]
                if not sources or not all(source_url(s["terms"]) for s in sources):
                    raise ValueError("Missing family attribution or terms")
                credits[k] = "こども家庭庁「保育所等関連状況取りまとめ」「保育提供体制の確保のための実施計画」を街模様が加工"
                terms[k] = {s["id"]: {f: s[f] for f in ("terms", "license")} for s in sources}
            elif k == KINKI:
                credits[k] = item["credit"] + "。 " + item["editing"]
                terms[k] = {"source": item["sourceUrl"], "usage": "地域別公表値を比較。利用条件は発行元にご確認ください。"}
            elif k == MONTHLY:
                credits[k] = item["sourceAttribution"] + "。 " + item["processedBy"] + "が加工"
                terms[k] = {"terms": item["terms"]}
            else:
                credits[k] = item["credit"]
                terms[k] = {field: item[field] for field in ("terms", "license")}
        return {
            "schemaVersion": 1, "dataset": DATASET, "withdrawn": self.withdrawn,
            "sourceVersions": {k: v["version"] for k, v in headers.items()},
            "credits": credits, "sourceTerms": terms,
            "methods": {
                "childcare": "両年とも年齢階級の欠測や未配分の人口がない市町村・特別区で、前年から当年にかけて年初の0〜14歳人口が減り、4月の保育申込者と待機児童が増えた地域。"
                             "1歳の実績は単独。1・2歳は前年に見込んだ4月とその実績、同じ将来の4月に対する計画の改定を分けて表示。",
                "market": "両指数とレインズが同じ単独都道府県をカバーする場合に、前年同月と当月の原数値を比較。"
                          "連続する6か月と前年の同じ6か月がそろえば前後3か月も比較。価格は原系列、販売量は季節調整済み。指数は月次の単純平均、成約報告は合計。2025年1月のシステム変更はまたがない。",
                "review": "数値、時点、増減の説明は計算で確定。AIの補足は入力と引用の一致を検査し、人が採用を判断。補足がなくても集計結果と読み方を表示。",
            },
        }

    @cached_property
    def release(self):
        return read_manifest(self.root)

    def checked_page(self, code):
        """A valid publication hash alone does not make an old statistic current."""
        path = self.root / DATASET / "areas" / f"{code}.json"
        checksum = self.release["sha256"][code]
        page = read_checked(path, checksum)
        expected = self.template(code)
        if (not expected or digest({k: v for k, v in page.items() if k != "readings"})
                != digest({k: v for k, v in expected.items() if k != "readings"})
                or page["readings"].keys() != expected["readings"].keys()):
            raise ChangedInputs("Published comparison evidence no longer matches its source")
        for key, current in expected["readings"].items():
            used = page["readings"][key]
            if not isinstance(used, dict):
                raise ChangedInputs("Malformed published comparison")
            candidate = current
            if "perspective" in used:
                # Revalidate selected prose even if an outer hash was recomputed.
                # A supplement can never replace a reproducible reading.
                import draft_regional_insight as draft
                extra = used["perspective"]
                if (template_only(page) or not isinstance(extra, dict)
                        or set(extra) != {"title", "body", "next"}):
                    raise ChangedInputs("Unexpected published supplement")
                try:
                    verified = draft.validate_reading(
                        {**extra, "evidence": current["evidence"]}, current["evidence"],
                        comparison=page["scope"], editorial=True,
                    )
                except draft.DraftError as error:
                    raise ChangedInputs("Invalid published supplement") from error
                candidate = {**current, "method": "ai-assisted",
                             "perspective": {k: verified[k] for k in extra}}
            if used != candidate:
                raise ChangedInputs("Published comparison citations or summary changed")
        return expected, page

    def selection(self, code, purpose, template):
        reading = template["readings"][purpose]
        return {
            "areaCode": code, "baseAreaName": template["areaName"], "purpose": purpose,
            "evidence": template["evidence"], "excludedEvidence": [], "readingCaution": reading["caution"],
            "areaChecksum": self.release["sha256"][code], "releaseVersion": self.release["version"],
            "comparison": template["scope"], "inputDigest": reading["inputDigest"], "template": reading,
        }
