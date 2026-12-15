import os
from contextlib import closing
from datetime import UTC, datetime
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from poopec_2.book_history import book_reading, database, record_depth


class HistoricalBookTest(TestCase):
    def setUp(self):
        state = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, STATE_DIRECTORY=state))

    def bar(self, i, samples=48, last=285):
        with closing(database()) as db, db:
            db.execute("INSERT INTO bars VALUES (?, ?, ?, ?)",
                       ((i+1)*300, samples*i/100, samples, (i*300+last)//5))

    def reading(self, n):
        return book_reading(datetime.fromtimestamp(n*300, UTC))

    def test_archive_cannot_replace_live_changes(self):
        with closing(database()) as db, db:
            db.execute("CREATE TABLE archive_seed (end INTEGER PRIMARY KEY, mean REAL)")
            db.executemany("INSERT INTO archive_seed VALUES (?, ?)",
                           [(i*300, i/100) for i in range(-20, 0)])
        for i in range(25):
            self.bar(i)
            with self.assertRaisesRegex(ValueError, "26 recorded"):
                self.reading(i+1)
        self.bar(25)
        stamp, mean, score = self.reading(26)
        self.assertEqual(stamp.timestamp(), 7800-15)
        self.assertAlmostEqual(mean, 0.25)
        self.assertEqual(score, 100)

    def test_sparse_early_and_missing_bars_break_continuity(self):
        for i in range(26):
            self.bar(i)
        self.bar(26, samples=47)
        self.bar(27, last=280)
        for n in (27, 28, 29):
            with self.assertRaises(ValueError):
                self.reading(n)
        for i in range(29, 54):
            self.bar(i)
        with self.assertRaises(ValueError):
            self.reading(54)
        self.bar(54)
        self.assertEqual(self.reading(55)[2], 100)

    def test_duplicate_slot_counts_only_once(self):
        session = Mock()
        session.get.return_value.json.return_value = {
            "E": 1000, "bids": [["99", "3"]], "asks": [["101", "1"]]}
        record_depth(session)
        record_depth(session)
        with closing(database()) as db:
            self.assertEqual(db.execute("SELECT samples, total FROM bars").fetchone(), (1, 0.5))
