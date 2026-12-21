"""A period can be corroborated without accepting an entire suspect detail page."""
from copy import deepcopy
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import collect_development_discovery as discovery
import project_period_evidence as evidence
from project_period_holds import visible_text
from project_periods import reversed_periods
from project_update_policy import ProjectReviewRequired, check_discovery
from verify_project_history import verify_discovery

SOURCE = "aichi-eia"
ROOT = "https://www.pref.aichi.jp/site/assessment/"
KEY = "nagoya-mikawa-douro"
TITLE = "(仮称)名古屋三河道路(西知多道路~名豊道路区間)"
STAGE = "環境影響評価方法書手続"
BAD = "縦覧期間 2026年1月6日～2025年2月6日（2月20日 住民意見の提出期限）"
GOOD = BAD.replace("2025年", "2026年")
MEETING = "2026年5月8日 環境影響評価審査会"
T1 = "2026-12-21T20:00:00Z"
T2 = "2026-12-22T04:00:00Z"
T3 = "2026-12-23T04:00:00Z"


def fixture(entry, page):
    ref = entry["reference"]
    doc = (f'<h1>{ref["title"]}</h1><p>{ref["period"]}</p><p>{ref.get("deadline", "")}</p>').encode()
    entry["primary"]["sha256"] = sha256(page).hexdigest()
    ref["sha256"] = sha256(doc).hexdigest()
    ref["textSha256"] = sha256(visible_text(doc).encode()).hexdigest()
    proof = evidence.receipt(entry)
    return {proof["record"]: (entry, proof)}, doc


def collect(source, record, body, previous=None, stamp=T1, reference=None):
    module = discovery.PARSER[source]
    warnings, coverage = [], discovery.ObservationCoverage()
    def get(url):
        if url == record["trackUrl"]:
            return body
        if isinstance(reference, Exception):
            raise reference
        if reference is None:
            raise AssertionError("Unexpected request for another publication")
        return reference

    with patch.object(module, "collect", return_value=[deepcopy(record)]):
        result = discovery.build(source, previous or {}, stamp, get, None, warnings.append, coverage)
    return result, coverage, warnings


def aichi(line, previous=None, stamp=T1, *, key=KEY, title=TITLE, stage=STAGE, tail="", reference=None):
    page = f'<div id="main"><h1>{title}</h1><h2>{stage}</h2><p>{line}</p>{tail}</div>'
    row = {"id": key, "title": title, "trackUrl": ROOT + key + ".html"}
    return collect(SOURCE, row, page.encode(), previous, stamp, reference)


def project(data):
    return data["projects"][0]


def facts(data):
    return project(data)["detail"]["facts"]


def validate(data, stamp, previous=None):
    prior = {r["id"]: r for r in (previous or {}).get("projects", [])}
    return verify_discovery({**data, "observedAt": stamp}, datetime.fromisoformat(stamp),
                            datetime.fromisoformat(data["baselineObservedAt"]), prior)


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        # Use the approved wording with small local HTML fixtures for every request.
        records, _ = evidence.registry()
        self.record = deepcopy(next(r for r, _ in records.values() if r["project"] == KEY))
        self.page = f'<div id="main"><h1>{TITLE}</h1><h2>{STAGE}</h2><p>{BAD}</p></div>'.encode()
        self.records, self.reference = fixture(self.record, self.page)
        self.retired = {}
        self.enterContext(patch.object(evidence, "registry", return_value=(self.records, self.retired)))

    def test_actual_held_period_can_use_registered_evidence_including_deadline(self):
        base = aichi(GOOD)[0]
        # Build the same hold as the pre-evidence collector.
        from project_period_holds import detail_hold
        import discovery_aichi
        body = f'<div id="main"><h1>{TITLE}</h1><h2>{STAGE}</h2><p>{BAD}</p></div>'.encode()
        before = deepcopy(base)
        row = project(before)
        row["periodHold"] = detail_hold(SOURCE, row, discovery_aichi.extract_detail(
            SOURCE, row["trackUrl"], body), body)
        result, coverage, warnings = aichi(BAD, before, T2, reference=self.reference)
        self.assertNotIn("periodHold", project(result))
        proof, = project(result)["periodEvidence"]
        self.assertTrue(proof["url"].endswith("nagoyamikawa-houhousyo-juuran.html"))
        self.assertEqual(proof["reported"], ["2026-01-06", "2025-02-06"])
        self.assertEqual(proof["accepted"], ["2026-01-06", "2026-02-06"])
        self.assertEqual(proof["deadline"], "2026-02-20")
        self.assertFalse(coverage.partial)
        self.assertFalse(warnings)
        self.assertEqual(facts(result), facts(base))
        self.assertEqual(project(result)["detail"]["factsObservedAt"], T2)
        self.assertEqual(project(before)["detail"]["factsObservedAt"], T1)
        self.assertNotIn("2025-02-20", json.dumps(facts(result)))
        validate(result, T2, before)
        self.assertTrue(check_discovery(SOURCE, before, {**result, "observedAt": T2}, "www.pref.aichi.jp"))
        repeat, counts, warnings = aichi(BAD, result, T3, reference=self.reference)
        self.assertEqual(repeat, result)
        self.assertFalse(warnings)
        self.assertFalse(counts.partial)
        changed = aichi(BAD, result, T3, reference=self.reference, tail=f"<p>{MEETING}</p>")[0]
        self.assertIn("2026-05-08", json.dumps(facts(changed)))
        self.assertEqual(project(result)["periodEvidence"], project(changed)["periodEvidence"])
        with self.assertRaises(ProjectReviewRequired):
            check_discovery(SOURCE, before, {**changed, "observedAt": T3}, "www.pref.aichi.jp")
        fixed = aichi(GOOD, result, T3)[0]
        self.assertNotIn("periodEvidence", project(fixed))
        self.assertNotIn("periodHold", project(fixed))
        self.assertEqual(project(fixed)["detail"]["factsObservedAt"], T3)
        validate(fixed, T3, result)

    def test_changed_clause_or_context_is_not_covered_by_old_proof(self):
        for options in [
            {"line": BAD.replace("2025年", "2024年")}, {"line": BAD.replace("2月20日", "2月21日")},
            {"line": BAD + "（訂正手続中）"}, {"line": BAD, "stage": "環境影響評価準備書手続"},
            {"line": BAD, "key": "another-road"}, {"line": BAD, "title": "別の事業"},
        ]:
            with self.subTest(options=options):
                result, counts, _ = aichi(**options)
                self.assertIn("periodHold", project(result))
                self.assertNotIn("periodEvidence", project(result))
                self.assertTrue(counts.partial)

    def test_unverified_period_does_not_suppress_an_independent_meeting(self):
        base = aichi(GOOD, key="other")[0]
        result, counts, _ = aichi(BAD, base, T2, key="other", tail=f"<p>{MEETING}</p>")
        self.assertTrue(counts.partial)
        self.assertIn("periodHold", project(result))
        self.assertIn("2026-05-08", json.dumps(facts(result)))
        self.assertNotIn("2025-02", json.dumps(facts(result)))
        self.assertEqual(project(result)["detail"]["factsObservedAt"], T1)
        self.assertEqual(project(result)["detail"]["partialObservedAt"], T2)
        self.assertEqual(facts(result)["procedures"][0]["events"][:2], facts(base)["procedures"][0]["events"])
        validate(result, T2, base)
        same, _, warnings = aichi(BAD, result, T3, key="other", tail=f"<p>{MEETING}</p>")
        self.assertFalse(warnings)
        self.assertEqual(same, result)
        for n in [0, 1]:
            bad = deepcopy(result)
            facts(bad)["procedures"][0]["events"][n]["dates"][-1] = "2026-02-24"
            with self.assertRaises(ValueError):
                validate(bad, T2, base)

    def test_unknown_first_period_keeps_only_independent_facts(self):
        result = aichi(BAD, key="other", tail=f"<p>{MEETING}</p>")[0]
        self.assertEqual([e["dates"] for e in facts(result)["procedures"][0]["events"]], [["2026-05-08"]])
        self.assertFalse(reversed_periods(result))
        validate(result, T1)

    def test_nagoya_independent_fields_are_collected_on_both_adapters(self):
        for source, record, kept, dropped in [
            ("nagoya-eia", {"events": [
                {"stage": "計画", "event": "縦覧期間", "date": "2026-01-06", "endDate": "2025-02-06"},
                {"stage": "計画", "event": "開催日", "date": "2026-05-08"}]},
             {"events": [{"stage": "計画", "event": "開催日", "date": "2026-05-08"}]}, "2025-02"),
            ("nagoya-planning-notices", {"startDate": "2026-01-06", "endDate": "2025-02-06",
                                         "viewingPeriod": "誤った原文", "location": "港区"},
             {"location": "港区"}, "誤った原文"),
        ]:
            row = {"id": "x", "title": "計画", "trackUrl": "https://www.city.nagoya.jp/details.html"}
            with self.subTest(source=source), patch.object(discovery.PARSER[source], "extract_detail", return_value=record):
                result, counts, _ = collect(source, row, '<div id="content"><div id="voice"><h1>計画</h1></div></div>'.encode())
                self.assertEqual(facts(result), kept)
                self.assertTrue(counts.partial)
                self.assertNotIn(dropped, json.dumps(facts(result), ensure_ascii=False))
                validate(result, T1)

    def test_changed_unavailable_or_retired_reference_cannot_refresh_a_correction(self):
        current = aichi(BAD, reference=self.reference)[0]
        for body in [OSError("offline"), self.reference + "<p>日程訂正</p>".encode(),
                     self.reference.replace("8年".encode(), "9年".encode())]:
            with self.subTest(body=body):
                result, counts, _ = aichi(BAD, current, T2, reference=body, tail=f"<p>{MEETING}</p>")
                self.assertIn("periodHold", project(result))
                self.assertNotIn("periodEvidence", project(result))
                self.assertTrue(counts.partial)
                self.assertIn("2026-05-08", json.dumps(facts(result)))
                self.assertNotIn("2025-02", json.dumps(facts(result)))
                validate(result, T2, current)
                restored = aichi(BAD, result, T3, reference=self.reference, tail=f"<p>{MEETING}</p>")[0]
                validate(restored, T3, result)
                self.assertNotIn("periodHold", project(restored))
        self.retired[next(iter(self.records))] = T2
        validate(current, T1)
        held = aichi(BAD, current, T3)[0]
        validate(held, T3, current)
        self.assertIn("periodHold", project(held))
        forged = deepcopy(current)
        project(forged)["detail"]["factsObservedAt"] = T3
        with self.assertRaises(ValueError):
            validate(forged, T3, held)

    def test_another_clause_or_an_ambiguous_extra_event_is_not_a_match(self):
        for line, tail in [
            (BAD + "（訂正）", f"<h2>準備書手続</h2><p>{BAD}</p>"),
            (BAD, f"<p>{BAD}</p>"),
            (BAD + " 3月1日 環境影響評価審査会", ""),
        ]:
            with self.subTest(line=line, tail=tail):
                data = aichi(line, tail=tail)[0]
                self.assertNotIn("periodEvidence", project(data))
                self.assertIn("periodHold", project(data))
                self.assertNotIn("2025-03", json.dumps(project(data).get("detail")))

    def test_quotes_must_resolve_to_a_distinct_document_for_the_same_procedure(self):
        evidence.check_originals(self.record, self.page, self.reference)
        with self.assertRaises(ValueError):
            evidence.check_originals(self.record, self.page, self.reference + b" ")
        ref = self.record["reference"]
        for change in [
            {"url": self.record["primary"]["url"] + "?same=true"},
            {"url": "https://example.com/test.html"},
            {"title": "別の事業の環境影響評価方法書"},
            {"title": "名古屋三河道路の準備書"},
            {"period": ref["period"].replace("2月6日", "2月9日")},
            {"deadline": ref["deadline"].replace("2月20日", "2月19日")},
            {"period": ref["period"].replace("令和8年2月", "2月")},
            {"sha256": self.record["primary"]["sha256"]},
        ]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                evidence.receipt({**self.record, "reference": {**ref, **change}})
        missing = deepcopy(self.record)
        missing["reference"].pop("deadline")
        with self.assertRaises(ValueError):
            evidence.receipt(missing)

    def test_tampering_or_silent_removal_is_rejected(self):
        state = aichi(BAD, reference=self.reference)[0]
        for key in ("record", "url", "checkedAt", "field", "reported", "accepted", "deadline"):
            changed = deepcopy(state)
            project(changed)["periodEvidence"][0][key] = "f" * 64
            with self.subTest(field=key), self.assertRaises(ValueError):
                validate(changed, T1)
        removed = deepcopy(state)
        project(removed).pop("periodEvidence")
        with self.assertRaises(ValueError):
            validate(removed, T2, state)
        for n in [0, 1]:
            changed = deepcopy(state)
            facts(changed)["procedures"][0]["events"][n]["dates"][-1] = "2026-02-27"
            with self.assertRaises(ValueError):
                validate(changed, T1)

    def test_corroboration_with_real_parsers_for_both_nagoya_formats(self):
        period = "令和8年1月6日から令和7年2月6日"
        url = "https://www.city.nagoya.jp/plan.html"
        title = "港区試験道路の環境影響評価準備書"
        for source, field, heading, fragment in [
            ("nagoya-eia", ["準備書段階", "環境影響評価準備書", "縦覧期間"], "縦覧期間：",
             f"<h2>事業概要</h2><h2>手続の状況</h2><h3>準備書段階</h3><h4>環境影響評価準備書</h4><p>縦覧期間：{period}</p>"),
            ("nagoya-planning-notices", ["detail", "viewingPeriod"], "閲覧期間",
             f"<h2>閲覧期間</h2><p>{period}</p><h2>計画提案の対象となった土地の区域</h2><p>港区</p>"),
        ]:
            page = f'<div id="content"><div id="voice"><h1>{title}</h1>{fragment}</div></div>'.encode()
            row = {"id": "road", "trackUrl": url, "title": title}
            entry = {"source": source, "project": "road", "title": title, "field": field,
                     "subject": "港区試験道路", "procedure": "環境影響評価準備書", "checkedAt": T1,
                     "primary": {"url": url, "text": heading + period},
                     "reference": {"url": url.replace("plan", "notice"), "title": title,
                                   "period": heading + period.replace("令和7年", "令和8年")}}
            records, doc = fixture(entry, page)
            with self.subTest(source=source), patch.object(evidence, "registry", return_value=(records, {})):
                evidence.check_originals(entry, page, doc)
                result, counts, _ = collect(source, row, page, reference=doc)
                validate(result, T1)
                self.assertFalse(counts.partial)
                self.assertEqual(counts.corroborated, 1)
                self.assertIn("2026-02-06", str(facts(result)))
                self.assertNotIn("2025-02-06", str(facts(result)))
                self.assertIn("periodEvidence", project(result))
                mismatched = page.replace(f"<h1>{title}</h1>".encode(), "<h1>別の道路</h1>".encode())
                held = collect(source, row, mismatched, reference=doc)[0]
                self.assertIn("periodHold", project(held))
                self.assertNotIn("periodEvidence", project(held))
                self.assertNotIn("detail", project(held))
                changed_title = deepcopy(entry)
                changed_title["primary"]["sha256"] = sha256(mismatched).hexdigest()
                with self.assertRaises(ValueError):
                    evidence.check_originals(changed_title, mismatched, doc)
                corrected = mismatched.replace("令和7年".encode(), "令和8年".encode())
                self.assertIn("periodHold", project(collect(source, row, corrected, held, T2)[0]))
                if source == "nagoya-planning-notices":
                    self.assertEqual(facts(result)["location"], "港区")
                    self.assertNotIn("令和7年", facts(result)["viewingPeriod"])
                else:
                    other = page.replace("準備書段階".encode(), "別段階".encode())
                    self.assertIn("periodHold", project(collect(source, row, other)[0]))

    def test_receipt_alone_can_close_a_partially_observed_page_but_not_change_any_fact(self):
        original = aichi(GOOD)[0]
        tail = f"<p>{MEETING}</p>"
        held = aichi(BAD, original, T2, reference=b"<html>unknown</html>", tail=tail)[0]
        validate(held, T2, original)
        self.assertEqual(project(held)["detail"]["partialObservedAt"], T2)
        complete = aichi(BAD, held, T3, reference=self.reference, tail=tail)[0]
        validate(complete, T3, held)
        complete["observedAt"] = T3
        self.assertEqual(facts(complete), facts(held))
        self.assertTrue(check_discovery(SOURCE, held, complete, "www.pref.aichi.jp"))
        for patch_name in ["pdf", "title", "status", "meeting", "stamp"]:
            forged = deepcopy(complete)
            if patch_name == "pdf":
                forged["pdfFingerprints"]["https://www.pref.aichi.jp/p.pdf"] = {"sha256": "a" * 64, "bytes": 12}
            elif patch_name == "title":
                project(forged)["title"] += "別事業"
            elif patch_name == "status":
                project(forged)["status"] = "完了"
            elif patch_name == "meeting":
                facts(forged)["procedures"][0]["events"][-1]["dates"] = ["2026-07-01"]
            else:
                project(forged)["detail"]["factsObservedAt"] = T2
            with self.subTest(variant=patch_name), self.assertRaises(ValueError):
                check_discovery(SOURCE, held, forged, "www.pref.aichi.jp")

    def test_two_registered_options_do_not_authorize_a_guess(self):
        conflicting = deepcopy(self.record)
        conflicting["reference"]["url"] += ".second.html"
        other, _ = fixture(conflicting, self.page)
        self.records.update(other)
        held, counts, _ = aichi(BAD)
        self.assertIn("periodHold", project(held))
        self.assertNotIn("periodEvidence", project(held))
        self.assertTrue(counts.partial)

    def test_another_period_in_same_procedure_cannot_discard_a_corroborated_deadline(self):
        extra = "<p>公表期間 2026年3月1日～2025年4月1日</p>"
        current, counts, _ = aichi(BAD, reference=self.reference, tail=extra)
        validate(current, T1)
        self.assertEqual(counts.held_details, 1)
        self.assertEqual(counts.corroborated, 1)
        events = facts(current)["procedures"][0]["events"]
        self.assertEqual([item["dates"] for item in events],
                         [["2026-01-06", "2026-02-06"], ["2026-02-20"]])
        repeat = aichi(BAD, current, T2, reference=self.reference, tail=extra)[0]
        self.assertEqual(repeat, current)
        validate(repeat, T2, current)
        tampered = deepcopy(current)
        facts(tampered)["procedures"][0]["events"][-1]["dates"] = ["2026-02-21"]
        with self.assertRaises(ValueError):
            validate(tampered, T1)
        restored = aichi(BAD, current, T3, reference=self.reference, tail=extra.replace("2025", "2026"))[0]
        self.assertNotIn("periodHold", project(restored))
        validate(restored, T3, current)

    def test_a_retained_citation_is_not_counted_as_a_new_confirmation(self):
        other = "<h2>別の手続</h2><p>公表期間 2026年3月1日～2025年4月1日</p>"
        partial, first, _ = aichi(BAD, reference=self.reference, tail=other)
        self.assertEqual(first.corroborated, 1)
        # The other procedure disappears so this detail cannot be refreshed.
        kept, later, _ = aichi(GOOD, partial, T2)
        self.assertEqual(later.corroborated, 0)
        self.assertEqual(project(kept), project(partial))
        validate(kept, T2, partial)

    def test_disappeared_or_incomplete_viewing_period_cannot_reuse_a_held_location(self):
        source = "nagoya-planning-notices"
        row = {"id": "p", "title": "道路計画", "trackUrl": "https://www.city.nagoya.jp/details.html"}

        def page(period, location):
            viewing = f"<h2>閲覧期間</h2><p>{period}</p>" if period else ""
            return (f'<div id="content"><div id="voice"><h1>道路計画</h1>{viewing}'
                    f'<h2>計画提案の対象となった土地の区域</h2><p>{location}</p></div></div>').encode()

        original = collect(source, row, page("2026年1月6日から2026年2月6日", "港区"))[0]
        held = collect(source, row, page("2026年1月6日から2025年2月6日", "港区"), original, T2)[0]
        self.assertIn("periodHold", project(held))
        for period in ("", "未定", "2026年1月6日"):
            with self.subTest(period=period):
                missing = collect(source, row, page(period, "中区"), held, T3)[0]
                self.assertEqual(project(missing), project(held))
                validate(missing, T3, held)
        refreshed = collect(source, row, page("2026年1月6日から2025年2月6日", "中区"), held, T3)[0]
        self.assertEqual(facts(refreshed)["location"], "中区")
        self.assertEqual(facts(refreshed)["endDate"], "2026-02-06")
        validate(refreshed, T3, held)

    def test_corrected_range_from_another_project_cannot_release_a_hold(self):
        accepted = aichi(GOOD)[0]
        held = aichi(BAD, accepted, T2, reference=b"missing reference")[0]
        page = self.page.replace(TITLE.encode(), "別の道路".encode()).replace(BAD.encode(), GOOD.encode())
        row = {"id": KEY, "title": TITLE, "trackUrl": ROOT + KEY + ".html"}
        mismatched, counts, _ = collect(SOURCE, row, page, held, T3)
        self.assertTrue(counts.partial)
        self.assertEqual(project(mismatched), project(held))
        validate(mismatched, T3, held)

    def test_number_and_title_of_nagoya_eia_detail_must_both_match(self):
        from discovery_nagoya import matches_project

        body = '<div id="content"><div id="voice"><h1>０１２．道路の手続の状況</h1></div></div>'.encode()
        self.assertTrue(matches_project("nagoya-eia", body, "12", "道路"))
        self.assertFalse(matches_project("nagoya-eia", body, "13", "道路"))
        self.assertFalse(matches_project("nagoya-eia", body, "12", "道路延伸"))
