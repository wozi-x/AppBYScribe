import csv
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from appbyscribe import extract as ex
from extract_fixtures import minute_rec, write_session


class DailyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "card"
        self.root.mkdir()
        self.out = Path(tmp.name) / "out"
        self.add(2, 2, 2)
        ex.run(self.root, self.out)

    def add(self, sid, day, hour):
        write_session(self.root, f"{sid:07}", datetime(2026, 1, day, hour), [minute_rec()] * 5)

    def test_backfill_and_rerun(self):
        self.add(1, 1, 22)
        self.add(3, 2, 12)
        history = ex.run(self.root, self.out)["history"]
        self.assertEqual(history["verified_sessions"], 1)
        self.assertEqual(history["new_session_ids"], ["0000001", "0000003"])
        self.assertFalse(ex.run(self.root, self.out)["history"]["new_session_ids"])
        day = self.out / "daily/2026-01-01"
        with (day / "summary.csv").open() as fh:
            self.assertEqual(next(csv.DictReader(fh))["session_ids"], "0000001;0000002")
        with (day / "minutes.csv").open() as fh:
            self.assertEqual(len(list(csv.DictReader(fh))), 10)
        self.assertTrue((self.out / "daily/2026-01-02/sessions.csv").exists())

    def check_preserved(self, pattern):
        before = ex.hash_tree(self.out)
        with self.assertRaisesRegex(ex.ExtractError, pattern):
            ex.run(self.root, self.out)
        self.assertEqual(ex.hash_tree(self.out), before)

    def test_missing_session(self):
        self.add(3, 2, 22)
        (self.root / "0000002").rename(self.root.parent / "removed")
        self.check_preserved("Missing files")

    def test_changed_session(self):
        (self.root / "0000002").rename(self.root.parent / "original")
        self.add(2, 2, 3)
        self.check_preserved("Changed files")

    def test_missing_manifest(self):
        (self.out / "manifest.json").unlink()
        self.check_preserved("no manifest")
