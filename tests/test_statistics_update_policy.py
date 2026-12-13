"""Exercise the statistics admission policy against committed Git changes."""

from contextlib import chdir
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from statistics_update_policy import CONDO, RENT, RENT_CSV, RENT_RAW, SERIES, check_statistics, git


class StatisticsPolicyTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.enterContext(chdir(directory))
        git("init", "-q")
        git("config", "user.name", "Test")
        git("config", "user.email", "test@example.invalid")

    def commit(self):
        git("add", "-A")
        git("commit", "-qm", "Statistics fixture")
        return git("rev-parse", "HEAD").decode().strip()

    def write(self, path, value):
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(value), encoding="utf-8")

    def condo(self, month, date, index=120, count=100, *, old_index=120, regions=SERIES, extra=None):
        raw = f"data/raw/{CONDO}"
        data = f"data/published/{CONDO}/current.json"
        number = month[-2:]
        digest = sha256(month.encode()).hexdigest()
        archive = f"residential-{month}-{digest[:12]}.xlsx"
        rows = [{"month": "2025-12", "index": old_index, "sampleCount": 100}]
        if month != "2025-12":
            rows.append({"month": month, "index": index, "sampleCount": count})
        edition = {"through": month, "releasedOn": date, "releaseSource": f"{number}.pdf",
                   "archiveSource": f"{number}.xlsx", "archiveBytes": 3, "archiveSha256": digest}
        self.write(f"{raw}/manifest.json", {**edition, "file": archive})
        self.write(f"{raw}/{archive}", "workbook")
        series = [{"code": code, "rows": rows} for code in regions]
        self.write(data, {**edition, "frequency": "monthly", "version": digest, "series": series, **(extra or {})})

    def test_condo_accepts_one_month_with_stable_history(self):
        self.condo("2025-12", "2026-02-02")
        base = self.commit()
        self.condo("2026-01", "2026-03-02", 125, 90)
        check_statistics(CONDO, base, self.commit())

    def test_condo_requires_manual_review_for_nonroutine_changes(self):
        self.condo("2025-12", "2026-02-02")
        base = self.commit()
        for month, args, reason in (
            ("2026-02", {}, "exactly one month"),
            ("2026-01", {"old_index": 119}, "history changed"),
            ("2026-01", {"regions": list(SERIES)[1:]}, "roster changed"),
            ("2026-01", {"index": 150}, "Large monthly value change"),
            ("2026-01", {"index": None}, "Missing or invalid monthly value"),
            ("2026-01", {"count": 49}, "Large monthly condominium sample count change"),
            ("2026-01", {"extra": {"frequency": "quarterly"}}, "schema"),
        ):
            with self.subTest(reason=reason):
                self.condo(month, "2026-03-02", **args)
                with self.assertRaisesRegex(ValueError, reason):
                    check_statistics(CONDO, base, self.commit())
                git("reset", "--hard", base)

    def rent(self, month, *, value="1010", old_value="1000", previous=None):
        code, closed = "27140", "04202"
        table_id = "0003421913"
        stamp = "2025-12-26" if month == "2025-11" else "2026-01-26"
        publication = stamp + "T08:30:00+09:00"
        snapshot = sha256(month.encode()).hexdigest()
        months = [("2025-11", old_value)]
        if previous:
            months.append((month, value))
        rows = []
        times = []
        for period, price in months:
            year, number = period.split("-")
            times.append(f"{year}00{number}{number}")
            rows.append(f'<tr><th data-unique="{times[-1]}">{year}年{number}月</th><td>{price}</td><td>***</td></tr>')
        table = f'''
<table class="stat-dbview-display-table-view">
<thead><tr><th></th><th data-unique="{code}@0020">価格 【円】</th><th data-unique="{closed}@0020">価格 【円】</th></tr>
<tr><th data-unique="{code}">Sakai</th><th data-unique="{closed}">Ishinomaki【2019年12月掲載終了】</th></tr>
</thead><tbody>{''.join(rows)}</tbody></table>'''
        request = {
            "rowDispTableNm1": f"S4ARF_{table_id}_TIME", "colDispTableNm1": f"S4ARF_{table_id}_AREA",
            "colDispTableNm2": f"S4ARF_{table_id}_BUN01", "etcDispTableNm2": f"S4ARF_{table_id}_BUN02",
            "colItemList2": "0020", "etcItem1": "10", "etcItem2": "03001", "replaceSpChars": "0",
            "colItemList1": f"{code},{closed}", "rowItemList1": ",".join(times),
        }
        move_data = dict.fromkeys(("rightMoveFlg", "underMoveFlg", "leftMoveFlg", "upMoveFlg"), "0")
        specs = {}
        for kind, body in (("model", months), ("table", {"requestData": request, "moveData": move_data, "table": table})):
            digest = sha256(json.dumps(body).encode()).hexdigest()
            path = f"objects/{digest}.{kind}.json"
            specs[kind] = {"path": path, "sha256": digest}
            self.write(RENT_RAW + path, body)
        meta = {"latest_month": month, "published_at": publication,
                "revision": f"{month}-{stamp.replace('-', '')}T083000JST"}
        manifest = {"source_metadata": meta, "previous_snapshot_id": previous, "snapshot_id": snapshot,
                    "stat_data_id": table_id, "model": specs["model"], "sources": [specs["table"]]}
        self.write(RENT_RAW + "current.json", manifest)
        self.write(RENT_RAW + f"snapshots/{snapshot}.json", manifest)
        self.write(RENT_CSV, months)
        self.write(f"data/published/{RENT}/current.json", {
            "through": month, "areas": {code: "", closed: ""}, "version": snapshot,
        })
        self.write(f"data/published/{RENT}/areas/{code}.json", months)
        return snapshot

    def test_rent_accepts_one_month_and_preserves_closed_series(self):
        snapshot = self.rent("2025-11")
        base = self.commit()
        self.rent("2025-12", previous=snapshot)
        check_statistics(RENT, base, self.commit())

    def test_rent_history_unavailable_and_large_movement_require_review(self):
        snapshot = self.rent("2025-11")
        base = self.commit()
        for args, reason in (
            ({"old_value": "1001"}, "Rent history changed"),
            ({"value": "***"}, "Missing or incomparable"),
            ({"value": "1101"}, "Large monthly value change"),
        ):
            with self.subTest(reason=reason):
                self.rent("2025-12", previous=snapshot, **args)
                with self.assertRaisesRegex(ValueError, reason):
                    check_statistics(RENT, base, self.commit())
                git("reset", "--hard", base)

    def test_rent_rejects_overwriting_an_archive_and_extra_paths(self):
        snapshot = self.rent("2025-11")
        base = self.commit()
        for path in (RENT_RAW + f"snapshots/{snapshot}.json", f"data/published/{RENT}/extra.json"):
            with self.subTest(path=path):
                self.rent("2025-12", previous=snapshot)
                self.write(path, {})
                with self.assertRaisesRegex(ValueError, "Unexpected rent update files or archive edits"):
                    check_statistics(RENT, base, self.commit())
                git("reset", "--hard", base)

    def test_unexpected_path_does_not_appear_in_review_reason(self):
        self.condo("2025-12", "2026-02-02")
        base = self.commit()
        self.condo("2026-01", "2026-03-02")
        self.write(f"data/raw/{CONDO}/untrusted-name.json", {})
        with self.assertRaises(ValueError) as raised:
            check_statistics(CONDO, base, self.commit())
        self.assertNotIn("untrusted-name", str(raised.exception))

    def test_duplicate_data_fields_require_review(self):
        self.condo("2025-12", "2026-02-02")
        base = self.commit()
        self.condo("2026-01", "2026-03-02")
        path = Path(f"data/published/{CONDO}/current.json")
        path.write_text('{"frequency":"untrusted-value",' + path.read_text(encoding="utf-8")[1:], encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "^Duplicate statistics data fields$"):
            check_statistics(CONDO, base, self.commit())

    def test_other_source_requires_manual_review(self):
        for source in ("housing-starts", "osaka-sale-offers", "shinshiro-sale-offers"):
            with self.subTest(source=source), self.assertRaisesRegex(ValueError, "requires manual review"):
                check_statistics(source, "a" * 40, "b" * 40)
