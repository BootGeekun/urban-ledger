"""Private analyses must not conflate different samples or write published data."""

from decimal import Decimal
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from private_market_reading import months, paired_estates, relative, gap, retain, reference, rounded


class LocalEvidence(unittest.TestCase):
    def test_match_months(self):
        series = [10] * 12 + [10] * 9 + [12] * 3
        self.assertEqual([relative(series, h) for h in (3, 6, 12)], [20, 10, 5])
        series[11] = None
        self.assertIsNone(relative(series, 3))
        self.assertIsNone(relative([0] * 12 + [3] * 12, 12))
        with self.assertRaises(ValueError):
            relative(series[1:], 3)
        self.assertEqual(gap(0, 2), -2)
        self.assertIsNone(gap(1, 0, relative=True))
        self.assertEqual(rounded(Decimal("-.005")), -0.01)
        self.assertEqual(reference("2026年9月末"), "2026-09")
        with self.assertRaises(ValueError):
            reference("2026年9月")

    def test_property_mix_and_missingness(self):
        periods = months("2026-11", 24)
        observations = {m: {i: Decimal("97.0") for i in range(12)} for m in periods}
        for month in periods[12:]:
            observations[month].update({i: Decimal("98.5") for i in range(6)})
            observations[month][7] = Decimal("91")
            observations[month][13] = Decimal("28")
        del observations[periods[0]][10]
        observations[periods[20]][11] = None
        self.assertEqual(
            paired_estates(observations, "2026-11", 12),
            {"matched": 10, "medianChangePt": 1.5, "higher": 6, "lower": 1},
        )
        self.assertEqual(paired_estates(observations, "2026-11", 3)["matched"], 12)
        del observations[periods[-1]][1]
        self.assertEqual(
            paired_estates(observations, "2026-11", 12),
            {"matched": 9, "medianChangePt": None, "higher": None, "lower": None},
        )

    def test_private_retention(self):
        item = dict(provider="nre", through="2026-11", privateReviewOnly=True, result=2)
        with self.assertRaises(ValueError):
            retain(item, ROOT / "data" / "published")
        with TemporaryDirectory() as path:
            folder = Path(path)
            first = retain(item, folder)
            self.assertEqual(first, retain(item, folder))
            self.assertEqual(first.stat().st_mode & 0o077, 0)
            self.assertNotEqual(first, retain(dict(item, result=1), folder))
            self.assertEqual(len(list(folder.iterdir())), 2)
            first.write_bytes(b"bad")
            with self.assertRaises(ValueError):
                retain(item, folder)
            with self.assertRaises(ValueError):
                retain(dict(item, through="../x"), folder)
