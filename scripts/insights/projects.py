"""Assemble an offline editorial review from private records and pinned evidence."""

import argparse
from datetime import datetime, timezone
from hashlib import sha256
from html import escape
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit

from project_history_index import accepted_observations, index_path


ROOT = Path(__file__).resolve().parents[2]
KINDS = {"procedure": "手続", "target": "目標", "plan": "予定", "estimate": "試算", "actual": "実績", "context": "背景統計"}
ROLES = {"current": "最新確認版", "history": "履歴", "context": "背景"}
PURPOSES = {"common": "共通", "sell": "売却", "buy": "購入", "move": "転居", "land": "土地活用"}
OUTLOOK_KINDS = {"target", "plan", "estimate"}


def instant(value):
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() is None:
        raise ValueError("Timestamp requires a time zone")
    return parsed


def pointer(value, path):
    for part in path.removeprefix("/").split("/") if path else ():
        part = part.replace("~1", "/").replace("~0", "~")
        value = value[int(part)] if isinstance(value, list) else value[part]
    return value


def under(root, relative):
    target = (root / relative).resolve()
    if Path(relative).is_absolute() or not target.is_relative_to(root.resolve()):
        raise ValueError("Evidence path leaves its root")
    return target


def private_location(path, ledger):
    # File permissions do not prevent a public build or a Git commit from copying a draft.
    path = path.resolve()
    for directory in (path, *path.parents):
        if (directory in (ROOT, ledger.resolve()) or (directory / ".git").exists()
                or any((directory / name).exists() for name in
                       ("wrangler.jsonc", "wrangler.toml", "vite.config.ts", "vite.config.js"))):
            raise ValueError("Keep private review files outside repositories and deployment directories")


def evidence_bytes(source, ledger, primary, as_of):
    kind = source["kind"]
    if kind == "primary":
        return under(primary, source["path"]).read_bytes()
    if kind == "area":
        dataset, area = source["dataset"], source["area"]
        if not re.fullmatch(r"[a-z0-9-]+", dataset) or not re.fullmatch(r"[a-z0-9-]+", area):
            raise ValueError("Invalid dataset or area")
        folder = ledger / "data/published" / dataset
        manifest = json.loads((folder / "current.json").read_bytes())
        digest = manifest["sha256"][area] if "sha256" in manifest else manifest["areas"][area]["sha256"]
        if digest != source["sha256"]:
            raise ValueError("Adopted area version changed")
        return (folder / "areas" / (area + ".json")).read_bytes()
    if kind != "observation":
        raise ValueError("Unknown evidence kind")
    collector, stamp = source["collector"], source["observedAt"]
    if not re.fullmatch(r"[a-z0-9-]+", collector):
        raise ValueError("Invalid collector")
    index = (ledger / index_path(collector)).read_bytes()
    observations = accepted_observations(collector, index)
    if observations[-1] != {"observedAt": stamp, "sha256": source["sha256"]}:
        raise ValueError("Adopted observation changed")
    if instant(stamp) > as_of:
        raise ValueError("Adopted observation is later than the review time")
    filename = stamp.replace(":", "-") + ".json"
    return (ledger / "data/published/project-history" / collector / filename).read_bytes()


def check_evidence(source, ledger, primary, as_of):
    try:
        url = urlsplit(source["url"])
        if url.scheme != "https" or not url.hostname or url.username or url.password or not source["locator"].strip():
            raise ValueError("Official HTTPS URL and locator required")
        body = evidence_bytes(source, ledger, primary, as_of)
        if sha256(body).hexdigest() != source["sha256"]:
            raise ValueError("Pinned bytes changed")
        if source["kind"] != "primary":
            record = json.loads(body)
            if source["kind"] == "observation" and (
                record.get("source") != source["collector"] or record.get("observedAt") != source["observedAt"]
            ):
                raise ValueError("Observation identity mismatch")
            if "record" in source:
                select = source["record"]
                matches = [row for row in pointer(record, select["at"]) if row.get(select["key"]) == select["value"]]
                if len(matches) != 1:
                    raise ValueError("Selected evidence row is missing or duplicated")
                record = matches[0]
            for path, expected in source["expect"].items():
                if pointer(record, path) != expected:
                    raise ValueError("Selected evidence value changed")
        elif "contains" in source:
            decoded = body.decode("utf-8")
            if not all(part in decoded for part in source["contains"]):
                raise ValueError("Expected text missing from pinned source")
    except OSError as error:
        return {"state": "needs_recheck", "reason": str(error), "unreadable": True}
    except (ValueError, KeyError, TypeError, AttributeError, IndexError) as error:
        return {"state": "needs_recheck", "reason": str(error)}
    return {"state": "pinned"}


def assemble(spec, ledger, primary, as_of):
    if type(spec["schemaVersion"]) is not int or spec["schemaVersion"] != 1 or not spec["projects"]:
        raise ValueError("Unsupported or empty project review input")
    result = []
    seen = set()
    for project in spec["projects"]:
        project_id = project["id"]
        if not re.fullmatch(r"[a-z0-9-]+", project_id) or project_id in seen:
            raise ValueError("Project IDs must be unique slugs")
        seen.add(project_id)
        entries = project["evidence"]
        checks = {key: check_evidence(source, ledger, primary, as_of) for key, source in entries.items()}
        if not entries or not any(e["kind"] == "observation" for e in entries.values()):
            raise ValueError(f"An accepted observation is required for {project_id}")
        if not project["regions"] or any(not re.fullmatch(r"[0-9]{5}", area["code"]) for area in project["regions"]):
            raise ValueError(f"Invalid regions for {project_id}")
        claims = []
        for claim in project["claims"]:
            if claim["kind"] not in KINDS or claim["role"] not in ROLES or not claim["asOf"].strip():
                raise ValueError(f"Invalid claim for {project_id}")
            checks_for_claim = claim["evidence"]
            if not checks_for_claim or set(checks_for_claim) - entries.keys():
                raise ValueError(f"Missing claim evidence for {project_id}")
            if claim["kind"] in OUTLOOK_KINDS and not claim.get("publisher", "").strip():
                raise ValueError(f"A plan or target needs an attributed publisher for {project_id}")
            state = "review_only"
            if any(checks[key]["state"] != "pinned" for key in checks_for_claim):
                state = "needs_recheck"
            if "expiresAt" in claim and as_of >= instant(claim["expiresAt"]):
                state = "expired"
            claims.append({**claim, "state": state})
        if not claims or not project["unknown"] or not project["watch"]:
            raise ValueError(f"Missing claims, uncertainty or change triggers for {project_id}")
        if not project["readings"] or set(project["readings"]) - PURPOSES.keys():
            raise ValueError(f"Invalid reading purposes for {project_id}")
        recheck = {key for key, status in checks.items() if status["state"] != "pinned"}
        for claim in claims:
            if claim["state"] == "expired" and claim["role"] == "current":
                recheck.update(claim["evidence"])
        readings = {}
        for purpose, reading in project["readings"].items():
            if (not reading["text"].strip() or not reading["evidence"]
                or set(reading["evidence"]) - entries.keys()):
                raise ValueError(f"Missing reading evidence for {project_id}")
            affected = recheck.intersection(reading["evidence"])
            readings[purpose] = {**reading, "state": "needs_recheck" if affected else "review_only"}
        state = "needs_recheck" if recheck else "review_only"
        result.append({**project, "claims": claims, "readings": readings, "evidenceChecks": checks, "state": state})
    return {"schemaVersion": 1, "asOf": as_of.isoformat(), "visibility": "private_review", "projects": result}


def markdown(report):
    lines = [f"# 開発計画{len(report['projects'])}件の非公開レビュー",
             "", f"照合基準時点 `{report['asOf']}`", "",
             "証拠ファイルの照合は編集承認と別です。最新確認版は確認基準の資料上の状態を示します。",
             "予定や手続の扱いが変わると、影響する記述を再確認します。"]
    for project in report["projects"]:
        regions = "、".join(f"{region['name']}（{region['code']}、{region['relation']}）" for region in project["regions"])
        review = "要再確認" if project["state"] == "needs_recheck" else "非公開・要編集審査"
        lines.extend(["", f"## {project['title']}", "", regions, "", f"判定 **{review}**"])
        if project.get("summary"):
            lines.extend(["", project["summary"]])
        for heading, kinds in (("公表された実績・手続", {"actual", "procedure"}),
                               ("事業者・行政が示す目標・予定・試算", OUTLOOK_KINDS),
                               ("参考の市況・統計", {"context"})):
            section = [claim for claim in project["claims"] if claim["kind"] in kinds]
            if not section:
                continue
            lines.extend(["", f"### {heading}", ""])
            for claim in section:
                label = {"needs_recheck": "要再確認", "expired": "期限終了・履歴扱い"}.get(claim["state"], ROLES[claim["role"]])
                if claim["kind"] != "context":
                    label += f"・{KINDS[claim['kind']]}"
                when = claim["asOf"]
                if "publisher" in claim:
                    when = f"{claim['publisher']}、{when}"
                expiry = f" 適用終了 `{claim['expiresAt']}`" if "expiresAt" in claim else ""
                ids = "、".join(claim["evidence"])
                lines.append(f"- **{label}**（{when}） {claim['text']}{expiry} ［{ids}］")
        lines.extend(["", "### 街模様の読み解きと次に確認すること", ""])
        for purpose, label in PURPOSES.items():
            if purpose not in project["readings"]:
                continue
            reading = project["readings"][purpose]
            if reading["state"] == "needs_recheck":
                label += "・要再確認"
            lines.append(f"- **{label}** {reading['text']} ［{'、'.join(reading['evidence'])}］")
        lines.extend(["", "### 未確認事項", "", *[f"- {item}" for item in project["unknown"]],
                      "", "### 再確認する条件", "", *[f"- {item}" for item in project["watch"]], "", "### 出典と参照箇所", ""])
        for key, source in project["evidence"].items():
            check = project["evidenceChecks"][key]
            label = "照合済み" if check["state"] == "pinned" else "要再確認"
            link = f" [公式資料](<{escape(source['url'], quote=False)}>)" if check["state"] == "pinned" else ""
            lines.append(f"- {key} {source['locator']}（{label}）{link}")
    return "\n".join(lines) + "\n"


def write_private(path, content):
    with NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as temporary:
        temp_path = Path(temporary.name)
        try:
            temporary.write(content)
            temporary.close()
            temp_path.replace(path)
        finally:
            temp_path.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ledger", type=Path, default=ROOT)
    parser.add_argument("--primary-root", type=Path, required=True)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--as-of", type=instant, default=None)
    args = parser.parse_args()
    as_of = args.as_of or datetime.now(timezone.utc)
    try:
        private_location(args.out, args.ledger)
        private_location(args.input, args.ledger)
        result = assemble(json.loads(args.input.read_bytes()), args.ledger, args.primary_root, as_of)
        args.out.mkdir(parents=True, exist_ok=True, mode=0o700)
        write_private(args.out / "review.json", json.dumps(result, ensure_ascii=False, indent=2) + "\n")
        write_private(args.out / "review.md", markdown(result))
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.error(str(error))
    pending = sum(p["state"] == "needs_recheck" for p in result["projects"])
    print(f"Prepared {len(result['projects'])} private reports, {pending} requiring new evidence checks")
    return 1 if pending else 0


if __name__ == "__main__":
    raise SystemExit(main())
