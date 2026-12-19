"""Project the verified graph onto existing private articles through exact citations only."""
from hashlib import sha256
import re

from insights.inputs import digest
from insights.project_candidates import _strict_json
from insights.projects import instant
from .history import changes_since, difference, exact, frames, select


# An explicit list keeps arbitrary observed text and nested objects out of the reader.
LABELS = {
    "status": "手続きの状況", "location": "所在地", "detail.location": "詳細資料の所在地",
    "title": "公表名", "project": "事業名", "storeName": "店舗名", "projectType": "事業の種類",
    "planName": "計画名", "region": "地域", "filedOn": "届出日", "certifiedOn": "認定日",
    "plannedOpeningOn": "開店予定日", "inspectionStartsOn": "縦覧開始日", "inspectionEndsOn": "縦覧終了日",
    "prefecturalOpinion": "府の意見", "startDate": "開始日", "endDate": "終了日", "changedOn": "変更日",
    "startsOn": "開始日", "endsOn": "終了日", "sourceUpdatedOn": "資料の更新日",
    "meetingDate": "会議日", "facts.openingTarget": "開業目標", "detail.officialTitle": "詳細資料の事業名",
    "detail.proposalDate": "提案日", "storeAreaM2": "店舗面積（㎡）",
}


def _value(value):
    if isinstance(value, str) and value.strip() and len(value) <= 160 and not re.search(r"[\x00-\x1f\x7f]", value):
        return value
    if type(value) in (int, float):
        return str(value)
    return None


def _dates(values, *, month=False):
    if not values or not isinstance(values, list):
        return None
    pattern = r"\d{4}-(?:0[1-9]|1[0-2])" + ("" if month else r"-(?:0[1-9]|[12]\d|3[01])")
    if not all(isinstance(v, str) and re.fullmatch(pattern, v) for v in values):
        return None
    if len(values) > 6:
        return f"{len(values)}件（直近 {max(values)}）"
    return "、".join(sorted(values))


def _display(row, cited_date):
    facts = row.facts
    route = facts.get("facts", {})
    values = {**facts, "facts.openingTarget": route.get("openingTarget")}
    if cited_date:
        values["sourceUpdatedOn"] = row.raw.get("sourceUpdatedOn")
    if isinstance(values.get("changedOn"), list):
        values["changedOn"] = _dates(values["changedOn"])
    labels = {label: _value(values[key]) for key, label in LABELS.items() if key in values and _value(values[key])}
    months = [v.get("asOfMonth") for v in route.get("listedReports", [])]
    if dates := _dates(months, month=True):
        labels["工事進捗資料の対象月"] = dates
    for group, label in ((facts.get("detail.procedures"), "手続きの記録"),
                         (row.documents.get("documents"), "掲載資料"),
                         (row.documents.get("detail.documents"), "詳細ページの資料")):
        if isinstance(group, list) and group:
            labels[label] = f"{len(group)}件"
    return labels


def _detail(a, b, cited_date=False):
    before, after = _display(a, cited_date), _display(b, cited_date)
    return [{"label": key, "before": before.get(key), "after": after.get(key)}
            for key in sorted(before.keys() | after.keys()) if before.get(key) != after.get(key)]


class References:
    """An edition's sources can be older than the latest adopted observation."""

    def __init__(self, root, data, edition_bytes, cases, trace):
        self.sha = sha256(edition_bytes).hexdigest()
        self.edition = _strict_json(edition_bytes)
        self.history = {key: frames(root, key, value) for key, value in data["sources"].items()}
        self.refs = {}
        articles = self.edition["projects"]
        if (self.edition.get("visibility") != "private_review" or self.edition.get("schemaVersion") != 1
                or cases["schemaVersion"] != 1 or not articles or len(articles) != len(cases["projects"])
                or len(articles) != len(trace)):
            raise ValueError("Expected one private article edition and its source traces")
        specs = {spec["id"]: spec for spec in cases["projects"]}
        for article in articles:
            pid = article["id"]
            spec = specs[pid]
            evidence = spec["evidence"]
            if (pid in self.refs or trace[pid]["evidence"] != {k: v["sha256"] for k, v in evidence.items()}
                    or article["sources"] != {k: {"url": v["url"], "locator": v["locator"]}
                                               for k, v in evidence.items()}):
                raise ValueError("Private edition, citations and evidence trace disagree")
            identity = article["identity"]
            mapped = {}
            for label, item in evidence.items():
                if item["kind"] in ("primary", "area"):
                    continue  # separate editorial checks still apply
                if item["kind"] != "observation":
                    raise ValueError("Unknown evidence class")
                source = item["collector"]
                history = self.history[source]
                pos = next((i for i, frame in enumerate(history) if frame.stamp == item["observedAt"]
                            and frame.sha == item["sha256"]), None)
                if pos is None or instant(item["observedAt"]) > instant(self.edition["asOf"]):
                    raise ValueError("Citation does not refer to an adopted observation at edition time")
                selector = item.get("record")
                rows = select(history[pos], source, selector)
                if len(rows) != 1 or not exact(rows[0], item["expect"]):
                    raise ValueError("Original cited row or quoted facts cannot be reproduced")
                row = rows[0]
                if label == identity["anchor"]:
                    if (source != identity["collector"] or not selector or selector["value"] != identity["record"]
                            or data["sources"][source]["publisher"] != identity["issuer"]
                            or identity["name"] not in (row.title, row.raw.get("name"), row.raw.get("planName"))):
                        raise ValueError("Report identity does not match its primary citation")
                mapped.setdefault(row.key, {})[label] = (pos, item)
            main = next((k for k, v in mapped.items() if identity["anchor"] in v), None)
            if main is None:
                raise ValueError("Missing article anchor")
            self.refs[pid] = (main, mapped)

    def delta(self, previous):
        changes = {}
        if previous:
            for source, history in self.history.items():
                if source in previous["sources"]:
                    changes.update(changes_since(history, previous["sources"][source]["observationCount"]))
                else:
                    changes.update({key: {"added"} for key in history[-1].rows})
        return changes


def _family(report, key):
    # Show immediate parents/parts only. Two distinct phases under the same
    # parent do not become a single project, nor do they inherit one address.
    roles = {key: "anchor"}
    node = report["nodeByRecord"].get(key)
    if node:
        for ref, group in report["nodes"].items():
            kind = ("same" if ref == node else "part" if ref in report["nodes"][node]["parts"]
                    else "parent" if node in group["parts"] else None)
            if kind:
                for member in group["members"]:
                    roles.setdefault(member, kind)
    return roles


def _location(report, key, code):
    row = report["records"].get(key)
    if not row:
        return "other", None, []
    points = list(row["locations"])
    for decision in report["locationDecisions"]:
        if decision["relation"] == "confirmed" and decision["record"] == key:
            points.extend(decision["links"])
    local = [link for link in points if link["areaCode"] == code]
    for kind in ("town", "municipality", "endpoint"):
        quotes = list(dict.fromkeys(link["quote"] for link in local if link["relation"] == kind))
        if quotes:
            return kind, "、".join(quotes)[:200], points
    if row["kind"] == "route":
        return "route", None, points
    return "other", None, points


def _compare(history, key, citations, current, prior):
    """Always evaluate both the old and new row using today's field rules."""
    start = (min(i for i, _ in citations.values()) if citations else
             prior["observations"] - 1 if prior else len(history) - 1)
    before = last = history[start].rows[key]
    if current is None:
        return "removed", before, [], {"removed"}
    reasons = set()
    interrupted = False
    interim = {}
    cited_date = any("/sourceUpdatedOn" in item["expect"] for _, item in citations.values())
    for i, frame in enumerate(history[start + 1:], start + 1):
        row = frame.rows.get(key)
        if not row:
            interrupted = True
            continue
        for pos, item in citations.values():
            if i <= pos:
                continue
            if len(select(frame, item["collector"], item.get("record"))) != 1:
                reasons.add("conflict")
            if not exact(row, item["expect"]):
                reasons.add("evidence")
        reasons.update(difference(last, row))
        for change in _detail(last, row, cited_date):
            interim[change["label"]] = change
        last = row
    if "evidence" in reasons and all(exact(last, item["expect"]) for _, item in citations.values()):
        # The intervening discrepancy still needs checking. Do not describe
        # the most recent record as contradicting the article after a reversal.
        reasons.remove("evidence")
        reasons.add("reverted")
    if interrupted:
        reasons.add("restored")
    if current["validSince"] > history[start].stamp:
        reasons.add("identity")
    state = ("restored" if interrupted else "updated" if reasons else "added" if not citations else
             "refreshed" if start + 1 < len(history) else "unchanged")
    changes = _detail(before, last, cited_date)
    # Net changes in another field (e.g. a new update date) must not hide
    # that the opening target temporarily differed and was then restored.
    net = {d["label"] for d in changes}
    changes.extend({**change, "label": name + "（途中の版から元の記載へ）"}
                   for name, change in sorted(interim.items()) if name not in net)
    return state, last, changes, reasons


def _risks(report, tracked):
    reasons = set()
    for edge in report["decisions"] + report["locationDecisions"]:
        if not tracked.intersection({edge.get("left"), edge.get("right"), edge.get("record")}):
            continue
        if "proposedRelation" in edge or edge["reason"] in ("competing_registration", "detail_conflict"):
            reasons.add("conflict")
        if any(v["status"] != "verified" for v in edge.get("votes", ())):
            reasons.add("pending")
    return reasons


def _article(refs, report, article, baseline):
    key, cited = refs.refs[article["id"]]
    roles = _family(report, key)
    for k in sorted(cited):
        roles.setdefault(k, "cited")
    reasons = _risks(report, set(roles))
    rows, current = [], {}
    anchor = article["identity"]["anchor"]
    transitions = {"anchor": "記事の基準", "same": "同じ事業", "part": "棟・工区", "parent": "全体事業",
                   "cited": "記事で併記", "former": "関係を再確認中"}
    if baseline is not None:
        for removed in sorted(baseline.keys() - roles.keys()):
            roles[removed] = "former"
    for k, role in roles.items():
        source = k.split(":")[0]
        ref = report["sources"][source]
        history = refs.history[source]
        record = report["records"].get(k)
        prior = baseline.get(k) if baseline is not None else None
        refs_for_row = cited.get(k, {})
        state, listing, edits, alerts = _compare(history, k, refs_for_row, record, prior)
        reasons.update(alerts)
        scope, locality, points = _location(report, k, article["areaCode"])
        if record and role != "former":
            if listing.title != record["title"]:
                raise ValueError("Tracked row differs from the matched listing")
            current[k] = {"role": role, "scope": digest(points), "fingerprint": record["fingerprint"],
                          "observations": len(history)}
            if prior:
                if current[k]["scope"] != prior["scope"]:
                    reasons.add("scope")
                if current[k]["fingerprint"] != prior["fingerprint"]:
                    reasons.add("identity")
        if baseline is not None and (not prior or prior["role"] != role):
            reasons.add("link")
            if prior:
                edits.insert(0, {"label": "記事との関係", "before": transitions[prior["role"]],
                                 "after": transitions[role]})
                if state not in ("removed", "restored"):
                    state = "updated"
        if role == "former":
            locality, scope = None, "other"
            listing = history[prior["observations"] - 1].rows[k]
            state = "detached"
        labels = sorted(refs_for_row, key=lambda v: (v != anchor, v))
        rows.append({"key": k, "role": role, "sourceId": labels[0] if labels else None,
                     **({"alsoCited": labels[1:]} if len(labels) > 1 else {}),
                     "title": listing.title, "publisher": ref["publisher"], "url": ref["url"],
                     "observedAt": ref["observedAt"], "scope": scope, "locality": locality,
                     "state": state, "changes": edits})
    return {"id": article["id"], "anchor": article["identity"]["anchor"],
            "status": "recheck" if reasons else "steady", "reasons": sorted(reasons), "records": rows}, current


def project(refs, report, revision, *, mode, matched_by, baselines=None):
    projects, comparison = [], {}
    for article in refs.edition["projects"]:
        anchor = article["id"]
        # Do not reset the other articles' baselines when one editor revises a story.
        binding = digest([article, refs.refs[anchor]])
        prior = baselines.get(anchor) if baselines else None
        baseline = prior["rows"] if prior and prior.get("binding") == binding else None
        item, current = _article(refs, report, article, baseline)
        projects.append(item)
        # A pending first run must not lock in an incomplete graph as the
        # authoritative baseline. Resolving it later is not a factual change.
        if baseline is not None or not item["reasons"]:
            comparison[anchor] = {"binding": binding, "rows": baseline if baseline is not None else current}
    return {"kind": "project_link_tracking", "schemaVersion": 1, "visibility": "private_review",
            "editionSha256": refs.sha, "revision": revision, "mode": mode, "matchedBy": matched_by,
            "projects": projects}, comparison
