"""Exercise the actual automatic-merge gate with complete, internally consistent editions."""

from calendar import monthrange
from copy import deepcopy
from datetime import date
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from observatory.editions import files, manifest, revision_id
from observatory.inputs import digest
from statistics_update_policy import check_observations, ManualReview


def advance(period, step=1):
    first = date.fromisoformat((period + "-01")[:10])
    year, offset = divmod(first.year * 12 + first.month - 1 + step, 12)
    days = monthrange(year, offset + 1)[1]
    day = days if first.day == monthrange(first.year, first.month)[1] else min(first.day, days)
    return date(year, offset + 1, day).isoformat()[:len(period)]


def later(code, step=1):
    old = json.loads((ROOT / "data/published" / code / "current.json").read_bytes())
    after = deepcopy(old)
    after["through"] = advance(old["through"], step)
    for row in after["rows"]:
        for k in ("period", "observedOn", "referenceMonth"):
            if k in row:
                row[k] = advance(row[k], step)
    return old, after


def assess(facts, *, captured="2027-01-01T00:00:00Z"):
    code = facts["source"]
    before = manifest(ROOT, code)
    previous = before["current"]
    prior = before["history"][previous]
    proof = dict(facts=facts, listing=prior["listing"], inputs=prior["inputs"])
    plan = dict(source=code, base=previous, changed=True,
                revision=revision_id(code, previous, digest(facts), proof["listing"]))
    update = files(code, before, plan, proof, captured)
    changes = {str(p): "M" if (ROOT / p).is_file() else "A" for p, b in update.items()
               if not (ROOT / p).is_file() or b != (ROOT / p).read_bytes()}

    def read(ref, path):
        return json.loads(update[Path(path)] if ref == "after" else (ROOT / path).read_bytes())

    with patch("statistics_update_policy.read_json", side_effect=read):
        check_observations(code, "before", "after", changes)


class RoutineRenewal(unittest.TestCase):
    def test_ordinary_renewal_of_coherent_months_quarters_or_years(self):
        for code, step in (("sakai-childcare", 1), ("yokohama-childcare", 1), ("meguro-childcare", 1),
                           ("saitama-town-population", 1), ("osaka-childcare-guides", 1),
                           ("kyoto-moves", 1), ("kawasaki-demography", 1),
                           ("sapporo-ward-population", 12), ("fukuoka-district-population", 3),
                           ("nagoya-childcare-capacity", 3)):
            with self.subTest(code=code):
                assess(later(code, step)[1])

    def test_advancing_only_one_row_does_not_refresh_the_whole_city(self):
        for code in ("sakai-childcare", "yokohama-childcare", "saitama-town-population"):
            with self.subTest(code=code):
                old, after = later(code)
                after["rows"][:-1] = old["rows"][:-1]
                with self.assertRaises(ManualReview):
                    assess(after)

    def test_application_month_cannot_hide_a_reused_observation_date(self):
        old, after = later("sakai-childcare")
        for row in after["rows"]:
            row["observedOn"] = old["rows"][0]["observedOn"]
        with self.assertRaises(ManualReview):
            assess(after)

    def test_skipped_month_is_a_reviewable_edition(self):
        with self.assertRaises(ManualReview):
            assess(later("kyoto-moves", 2)[1])

    def test_even_reconciling_city_and_ward_outliers_are_reviewed(self):
        for code, keys in (("kawasaki-demography", ["social", "net"]),
                           ("kyoto-moves", ["fromAbroad"]), ("kyoto-moves", ["toAbroad"])):
            with self.subTest(code=code, keys=keys):
                _, after = later(code)
                for row in after["rows"][:2]:
                    for key in keys:
                        row[key] += 10_000_000
                with self.assertRaises(ManualReview):
                    assess(after)
        # Opposite ward movements can cancel in the signed municipal total.
        _, after = later("kawasaki-demography")
        for i, delta in ((1, 10_000_000), (2, -10_000_000)):
            for key in ("social", "net"):
                after["rows"][i][key] += delta
        with self.assertRaises(ManualReview):
            assess(after)

    def test_a_sign_change_near_zero_is_ordinary(self):
        _, after = later("kawasaki-demography")
        change = -after["rows"][0]["net"] - 1
        for row in after["rows"][:2]:
            for key in ("social", "net"):
                row[key] += change
        assess(after)

    def test_an_age_group_disappearing_in_one_district_is_not_hidden_by_a_city_total(self):
        for code, step, field in (("fukuoka-district-population", 3, "under15"),
                                  ("sapporo-ward-population", 12, "over64"),
                                  ("sakai-childcare", 1, "places"), ("meguro-childcare", 1, "places"),
                                  ("yokohama-childcare", 1, "places")):
            with self.subTest(code=code):
                _, after = later(code, step)
                areas = sorted({r["area"] for r in after["rows"]})
                ward = max((r for r in after["rows"] if len(areas)==1 or r["area"] != areas[0]),
                           key=lambda r:r[field] or 0)
                self.assertGreater(ward[field], 30)
                for item in ([field, "withVacancy"] if field == "places" else [field]):
                    if code in {"sapporo-ward-population", "sakai-childcare", "yokohama-childcare"}:
                        parent = next(r for r in after["rows"] if r["area"] == areas[0] and r["key"] == ward["key"])
                        parent[item] -= ward[item]
                    ward[item] = 0
                with self.assertRaises(ManualReview):
                    assess(after)

    def test_a_few_booked_places_can_genuinely_go_to_zero(self):
        from statistics_update_policy import ordinary_local_change
        self.assertTrue(ordinary_local_change(4, 0))
        self.assertFalse(ordinary_local_change(None, 0))
        self.assertFalse(ordinary_local_change(0, None))
        self.assertFalse(ordinary_local_change(121, 5))
        self.assertTrue(ordinary_local_change(None, None))

    def test_new_notice_needs_a_checked_publication_date_and_matching_metadata(self):
        import hashlib
        from datetime import timedelta
        path = ROOT / "data/published/mitsui-project-news/current.json"
        facts = json.loads(path.read_bytes())
        release = date.fromisoformat(facts["through"]) + timedelta(days=1)
        url = facts["index"] + release.strftime("%Y/%m%d/")
        new = {**facts["rows"][0], "period": release.isoformat(), "url":url,
               "key":hashlib.sha256(url.encode()).hexdigest()}
        facts["rows"].append(new)
        facts["through"] = release.isoformat()
        previous = (release - timedelta(days=1)).isoformat()
        with self.assertRaises(ManualReview):
            assess(facts, captured=previous + "T14:59:59Z")
        assess(facts, captured=previous + "T15:00:00Z")
        del new["review"]
        with self.assertRaises(ManualReview):
            assess(facts, captured=previous + "T15:00:00Z")
