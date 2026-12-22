from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import publish_family_services as family
from family_childcare_local import attach_local_childcare


def ages(*counts):
    return [{"year": 2023 + index, "age0To14": n, "unallocatedPopulation": 0,
             "missingAgeBandCount": 0} for index, n in enumerate(counts)]


def school(year, value):
    return {
        "year": year, "asOf": f"{year}-05-01",
        "sourceIds": [f"school-{year}-{name}" for name in (
            "primary", "juniorHigh", "kindergarten", "integratedCenter", "compulsory",
        )],
        **{key: value for key in family.SCHOOL_SCALARS},
        "primaryByGrade": [value] + [0] * 5, "juniorHighByGrade": [value, 0, 0],
        "compulsoryByGrade": [value] + [0] * 8,
        "kindergartenByAge": {"3": value, "4": 0, "5": 0},
        "integratedCenterByAge": {"0": value, "1": 0, "2": 0, "3": 0, "4": 0, "5": 0},
    }


class PlanCoverageTest(unittest.TestCase):
    def series(self, field="applicants", edition=2026):
        annual = [{"year": y, "applicants": 20, "capacity": 30} for y in (2025, 2026)]
        plans = []
        for y in (2025, 2026):
            for target in range(y + 1, 2030):
                values = {"applicants": 7, "capacity": 8}
                if y == edition:
                    values[field] = 0
                plans.append({"edition": y, "year": target, "reasons": [],
                              "byAge": {k: dict(values) for k in ("0", "1-2", "3+")},
                              **{k: 3 * n for k, n in values.items()}})
        before, after = (p for p in plans if p["year"] == 2029)
        revision = {"year": 2029, "fromEdition": 2025, "toEdition": 2026, "reasons": [],
                    **{k + "Change": after[k] - before[k] for k in ("applicants", "capacity")}}
        return {"annual": annual, "plans": plans, "revision": revision}

    def test_all_age_bands_zero_throughout_one_edition_preserves_values(self):
        for field, edition, label in (("applicants", 2026, "申込者数"), ("capacity", 2025, "利用定員")):
            with self.subTest(field=field):
                raw = self.series(field, edition)
                before = deepcopy(raw)
                result = family.childcare_comparisons(raw)
                self.assertEqual(raw, before)
                self.assertEqual(result["annual"], raw["annual"])
                revision = result["revision"]
                self.assertIsNone(revision["applicantsChange"])
                self.assertIsNone(revision["capacityChange"])
                self.assertEqual(len(revision["reasons"]), 1)
                self.assertIn(label, revision["reasons"][0])
                for row, original in zip(result["plans"], raw["plans"], strict=True):
                    reasons = revision["reasons"] if row["edition"] == edition else []
                    self.assertEqual(row, {**original, "reasons": reasons})

    def test_single_year_partial_zero_missing_or_zero_actual_is_not_a_series_of_zeros(self):
        for case in ("single", "missing", "age", "year", "actual", "incomplete"):
            with self.subTest(case=case):
                raw = self.series()
                row = raw["plans"][-2]
                if case == "single":
                    # Only one year remains in this fixed planning cycle.
                    raw["plans"] = [{**raw["plans"][-1], "edition": 2028}]
                    raw["annual"][-1]["year"] = 2028
                    raw["revision"]["toEdition"] = 2028
                elif case == "missing":
                    row["byAge"]["0"]["applicants"] = None
                elif case == "age":
                    row["byAge"]["1-2"]["applicants"] = 2
                    row["applicants"] = 2
                elif case == "year":
                    row["applicants"] = None
                elif case == "actual":
                    raw["annual"][-1]["applicants"] = 0
                elif case == "incomplete":
                    raw["plans"].remove(row)
                self.assertEqual(family.childcare_comparisons(raw), raw)


class FamilyDirectionTest(unittest.TestCase):
    def test_two_years_in_one_direction_then_a_reversal(self):
        self.assertEqual(family.turns(ages(13, 12, 11, 12), []), ["childrenUp"])
        self.assertEqual(family.turns(ages(11, 12, 13, 12), []), ["childrenDown"])
        for counts in [(13, 12, 11), (4, 4, 7, 6), (4, 5, 4, 5), (4, 5, 6, 7), (4, None, 6, 3)]:
            with self.subTest(counts=counts):
                self.assertEqual(family.turns(ages(*counts), []), [])
        past = ages(11, 12, 13, 12)
        past[0]["year"] -= 1
        self.assertEqual(family.turns(past, []), [])

    def test_overlap_at_any_step_or_missing_age_breakdown_suppresses_a_turn(self):
        rows = ages(103, 101, 98, 103)
        for n, gap in ((1, 2), (2, 3), (2, 31)):
            with self.subTest(n=n, gap=gap):
                changed = deepcopy(rows)
                changed[n]["unallocatedPopulation"] = gap
                self.assertEqual(family.turns(changed, []), [])
        rows[2]["unallocatedPopulation"] = 2
        self.assertEqual(family.turns(rows, []), ["childrenUp"])
        rows[0]["missingAgeBandCount"] = 1
        self.assertEqual(family.turns(rows, []), [])
        rows[0]["missingAgeBandCount"] = 0
        rows[3]["unallocatedPopulation"] = None
        self.assertEqual(family.turns(rows, []), [])
        rows = ages(100, 108, 121, 120)
        rows[-1]["unallocatedPopulation"] = 1
        self.assertEqual(family.turns(rows, []), [])

    def test_moves_are_child_net_migration_only_and_require_adjacent_nonzero_years(self):
        # Sakai Nishi, 2024 and 2025. All ages remain net positive.
        moves = [{"year": 2024, "age0To14": 34, "netMigration": 81},
                 {"year": 2025, "age0To14": -6, "netMigration": 466}]
        self.assertEqual(family.turns([], moves), ["netOut"])
        moves[0]["age0To14"], moves[1]["age0To14"] = -1, 1
        self.assertEqual(family.turns(ages(12, 9, 5, 6), moves), ["childrenUp", "netIn"])
        moves[0]["year"] = 2023
        self.assertEqual(family.turns([], moves), [])
        moves[0].update(year=2024, age0To14=0)
        self.assertEqual(family.turns([], moves), [])


class CitySchoolsTest(unittest.TestCase):
    def test_only_years_shared_by_every_ward_are_aggregated(self):
        wards = [{"annual": [school(2025, 1), school(2026, 3)]}, {"annual": [school(2026, 2)]}]
        result = family.city_schools(wards)
        self.assertEqual(result["wardCount"], 2)
        self.assertEqual(result["annual"], [school(2026, 5)])
        wards[0]["annual"][-1]["kindergartenByAge"]["3"] = None
        row = family.city_schools(wards)["annual"][0]
        self.assertEqual(row["kindergartenByAge"], {"3": None, "4": 0, "5": 0})

    def test_reject_duplicate_year_wrong_date_or_mismatched_editions(self):
        valid = school(2026, 3)
        for other in [
                [valid, valid], [{**valid, "asOf": "2026-04-01"}],
                [{**valid, "sourceIds": ["school-2025-primary"]}], [school(2024, 2)], []]:
            with self.subTest(other=other), self.assertRaises(ValueError):
                family.city_schools([{"annual": [valid]}, {"annual": other}])


class FamilyReleaseTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.meta, cls.payloads = family.build()
        cls.by_id = {row["id"]: row for row in cls.meta["sources"]}

    def row(self, code):
        blob = self.payloads[code]
        self.assertEqual(sha256(blob).hexdigest(), self.meta["sha256"][code])
        return json.loads(blob)

    def test_complete_zero_runs_are_explained_in_the_publication(self):
        for blob in self.payloads.values():
            care = json.loads(blob).get("childcare")
            if not care:
                continue
            for annual in care["annual"]:
                future = [p for p in care["plans"] if p["edition"] == annual["year"]]
                expected = list(range(annual["year"] + 1, care["revision"]["year"] + 1))
                if len(expected) < 2 or sorted(p["year"] for p in future) != expected:
                    continue
                for key in ("applicants", "capacity"):
                    if annual[key] > 0 and all(p[key] == 0 for p in future):
                        self.assertTrue(all(p["reasons"] for p in future))
                        if annual["year"] in (care["revision"]["fromEdition"], care["revision"]["toEdition"]):
                            self.assertIsNone(care["revision"][key + "Change"])
                            self.assertTrue(care["revision"]["reasons"])

    def test_real_coverage_ward_parent_and_school_sum(self):
        self.assertEqual(len(self.payloads), 1912)
        self.assertEqual(len(self.by_id), len(self.meta["sources"]))
        self.assertNotIn("01696", self.payloads)
        cities, wards = {}, {}
        for code, blob in self.payloads.items():
            row = json.loads(blob)
            if row["geographyType"] == family.CITY:
                cities[code] = row
            elif row["geographyType"] == family.WARD:
                wards.setdefault(row["parentCode"], []).append(row)
        self.assertEqual(len(cities), 20)
        self.assertEqual(sum(map(len, wards.values())), 171)
        for code, city in cities.items():
            self.assertEqual(city["schools"]["wardCount"], len(wards[code]))
            for ward in wards[code]:
                self.assertEqual(city["prefectureName"], ward["prefectureName"])
                self.assertEqual(ward["cityServices"]["areaCode"], code)
                self.assertEqual(ward["cityServices"]["areaName"], city["areaName"])
                for key in family.CITY_SURVEYS:
                    self.assertNotIn(key, ward)
                    self.assertEqual(ward["cityServices"][key], city[key])
            for survey in city["schools"]["annual"]:
                yr = survey["year"]
                local = [next(row for row in w["schools"]["annual"] if row["year"] == yr)
                         for w in wards[code]]
                self.assertEqual(sum(r["primary"] for r in local), survey["primary"])
        nishi = self.row("27144")
        self.assertEqual(nishi["parentCode"], "27140")
        self.assertEqual(nishi["cityServices"]["areaName"], "堺市")
        self.assertNotIn("cityServices", self.row("13121"))

    def test_short_history_after_hamamatsu_boundary_change(self):
        for code in ("22138", "22139", "22140"):
            row = self.row(code)
            self.assertEqual(row["parentCode"], "22130")
            for series in ("ages", "moves"):
                self.assertTrue(all(v["year"] >= 2024 for v in row["demography"][series]))
            if len(row["demography"]["ages"]) < 4:
                self.assertFalse({"childrenUp", "childrenDown"} & set(row["demography"]["signals"]))

    def test_actual_survey_dates_and_plan_years(self):
        row = self.row("13121")
        for key, year, when, source in [
                ("childcare", 2026, "2026-04-01", "childcare-2026"),
                ("afterSchool", 2026, "2026-05-01", "club-2026"),
                ("medicalAid", 2025, "2025-04-01", "medical-2025")]:
            entry = next(q for q in row[key]["annual"] if q["year"] == year)
            self.assertEqual((entry["asOf"], entry["sourceId"]), (when, source))
            self.assertIn(source, self.by_id)
        care = row["childcare"]
        forecast = next(p for p in care["plans"] if p["edition"] == 2025 and p["year"] == 2026)
        self.assertEqual(forecast["sourceId"], "childcare-plan-2025")
        self.assertEqual(forecast["applicants"], 13660)
        self.assertEqual(next(r for r in care["annual"] if r["year"] == 2026)["applicants"], 13773)
        self.assertEqual(self.by_id[forecast["sourceId"]]["period"], "2025年度版")

    def test_childcare_references_are_weighted_counts_with_no_double_counted_wards(self):
        comparisons = self.meta["childcareBenchmarks"]
        for name, count, expected in [
                ("national", 1741, [(2797199, 483168, 2567, 1456), (2765235, 473953, 2254, 1361),
                                     (2729681, 468894, 2435, 1742)]),
                ("tokyoWards", 23, [(226526, 43400, 114, 93), (224607, 42695, 99, 88),
                                    (226677, 44988, 600, 547)])]:
            rows = {r["year"]: r for r in comparisons[name]}
            for year, values in enumerate(expected, start=2024):
                row = rows[year]
                self.assertEqual(tuple(row[k] for k in ("applicants", "oneYearApplicants", "waiting",
                                                        "oneYearWaiting")), values)
                self.assertEqual(row["sourceId"], f"childcare-{year}")
                self.assertEqual(row["municipalities"], count)
                self.assertEqual(row["provisional"], year == 2026)
        self.assertIn("暫定", "".join(self.by_id["childcare-2026"]["notes"]))

    def test_no_benchmark_when_an_age_band_or_year_is_missing(self):
        rows = self.row("13112")["childcare"]["annual"]
        for change in (lambda v: v.pop(0), lambda v: v[1]["byAge"]["1"].update(waiting=None),
                       lambda v: v[0].update(waiting=v[0]["waiting"] + 1)):
            altered = deepcopy(rows)
            change(altered)
            with self.assertRaises(ValueError):
                family.childcare_totals([rows, altered], [r["year"] for r in rows])

    def test_april_intake_and_district_counts_remain_separate_from_national_series(self):
        ward = self.row("13112")
        self.assertNotIn("localChildcare", self.row("13121"))
        if ward["childcare"]["annual"][-1]["year"] != 2026:
            self.assertNotIn("localChildcare", ward)
            return
        local = ward["localChildcare"]
        refs = {entry["id"]: entry for entry in local["sources"]}
        self.assertEqual(set(refs), {local["sourceId"], local["aprilSelectionSourceId"],
                                     local["monthlySelectionSourceId"]})
        self.assertFalse(set(refs) & self.by_id.keys())
        self.assertTrue(all(s["url"].startswith("https://www.city.setagaya.lg.jp/") for s in refs.values()))
        self.assertIn("転園", "".join(refs[local["aprilSelectionSourceId"]]["notes"]))
        self.assertIn("月別", refs[local["monthlySelectionSourceId"]]["name"])
        self.assertEqual(local["monthlySelection"], [
            {"month": "2026-05", "zeroYearCandidates": 508, "oneYearCandidates": 1166},
            {"month": "2026-10", "zeroYearCandidates": 1738, "oneYearCandidates": 911},
        ])
        source = refs[local["sourceId"]]
        self.assertEqual(source["publisher"], ward["areaName"])
        self.assertTrue(source["url"].endswith("/33363/9.pdf"))
        self.assertRegex(source["sha256"], "^[0-9a-f]{64}$")
        self.assertTrue(source["terms"].startswith("https://www.city.setagaya.lg.jp/"))
        self.assertEqual((local["reportedOn"], local["asOf"]), ("2026-05-28", "2026-04-01"))
        before, after = local["annual"]
        self.assertEqual([s["year"] for s in local["annual"]], [2025, 2026])
        self.assertEqual(after["oneYearAprilApplicants"] - before["oneYearAprilApplicants"], 330)
        self.assertEqual(after["oneYearPopulation"] - before["oneYearPopulation"], 118)
        self.assertEqual((after["aprilApplicants"], after["oneYearAprilApplicants"]), (6741, 3009))
        self.assertEqual(ward["childcare"]["annual"][-1]["byAge"]["1"]["applicants"], 4326)
        districts = {d["name"]: d["waiting"] for d in after["oneYearWaitingByDistrict"]}
        self.assertEqual((len(districts), sum(districts.values()), districts["玉川"] + districts["砧"]),
                         (5, 148, 110))
        self.assertEqual((before["oneYearLicensedNurseryVacancies"], after["oneYearLicensedNurseryVacancies"]),
                         (53, 24))
        self.assertEqual(local["oneYearSecondRoundPlaces"], 51)
        self.assertEqual(local["oneYearNewFacilityGoal"], {"targetMonth": "2027-04", "atLeast": 100})

    def test_stale_local_report_and_conflicting_district_totals_are_omitted(self):
        for correction in (False, True):
            ward = self.row("13112")
            ward.pop("localChildcare", None)
            series = ward["childcare"]["annual"]
            series[:] = [r for r in series if r["year"] <= 2026]
            if correction:
                series[-2]["byAge"]["1"]["waiting"] += 1
            else:
                series.append({"year": 2027, "asOf": "2027-04-01"})
            attach_local_childcare(family.ROOT, {"13112": ward})
            self.assertNotIn("localChildcare", ward)

    def check_invalid(self, kind, field, values, *, period=None):
        # Isolate the publication checks from parsing and hashing. Include the medical release
        # here because in 2025 it shared both the publisher and the date with childcare.
        sources = deepcopy(list(self.by_id.values()))
        if period:
            next(s for s in sources if s["id"] == "childcare-2025")["period"] = period
        table = {"areas": {"13121": {field: values}}, "sources": sources}
        region = {"areaCode": "13121", "areaName": "足立区", "geographyType": "special_ward"}
        header = {"yearlyVerification": [], "catalog": {"sha256": ""}, "version": "test"}
        with (patch.object(family, "FAMILY_SOURCES", {"fixture": (kind, field)}),
              patch.object(family, "geography", return_value=({"13121": region}, {("東京都", "足立区"): "13121"},
                                                             {"13121": "足立区"})),
              patch.object(family, "survey", return_value=header),
              patch.object(family, "read_checked"), patch.object(family, "population", return_value=[]),
              patch.object(family, "normalized", return_value=(table, "test")),
              self.assertRaises(ValueError)):
            family.build()

    def test_cross_survey_source_year_and_reference_month_must_match(self):
        adachi = self.row("13121")
        for kind, key, change in [
                ("childcare", "childcare", {"sourceId": "medical-2025"}),
                ("medical", "medicalAid", {"asOf": "2024-05-01"}),
                ("club", "afterSchool", {"asOf": "2026-04-01"}),
                ("school", "schools", {"sourceIds": ["school-2024-primary"]})]:
            with self.subTest(kind=kind, change=change):
                values = deepcopy(adachi[key])
                values["annual"][0].update(change)
                self.check_invalid(kind, key, values)
        self.check_invalid("childcare", "childcare", adachi["childcare"], period="2026年4月1日")

    def test_final_after_school_waiting_counts_require_their_own_date_area_and_coverage(self):
        rows = self.row("13121")["afterSchool"]
        final = next(x for x in rows["reportedWaits"] if x["year"] == 2025)
        self.assertEqual(final["waiting"], 179)
        self.assertFalse(final["preliminary"])
        self.assertEqual(final["sourceId"], "club-report-2025")
        for change in ({"preliminary": True}, {"sourceId": "club-2026"}, {"asOf": "2025-10-01"},
                       {"status": "notListed"}, {"waiting": None}, {"waiting": -1}, {"waiting": False}):
            data = deepcopy(rows)
            next(x for x in data["reportedWaits"] if x["year"] == 2025).update(change)
            with self.subTest(change=change):
                self.check_invalid("club", "afterSchool", data)
        for bad in ([], [final, final]):
            self.check_invalid("club", "afterSchool", {**rows, "reportedWaits": bad})

    def test_conflicting_plan_observation_edition_and_target_are_rejected(self):
        care = self.row("13121")["childcare"]
        for change in [{"sourceId": "childcare-2025"}, {"year": 2025}, {"year": 2027}, {"edition": 2026}]:
            with self.subTest(change=change):
                values = deepcopy(care)
                values["plans"][0].update(change)
                self.check_invalid("childcare", "childcare", values)
        care["revision"]["year"] = 2028
        self.check_invalid("childcare", "childcare", care)


if __name__ == "__main__":
    unittest.main()
