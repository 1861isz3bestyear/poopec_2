import os
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from poopec_2.book_history import book_reading
from poopec_2.signals import ConfirmationRule, Signals


class HistoricalBookTest(TestCase):
    def test_first_evaluation_and_next_bar(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "feed.sqlite"
        self.enterContext(patch.dict(os.environ, POOPEC_BOOK_DB=str(path)))
        with closing(sqlite3.connect(path)) as db:
            db.execute("CREATE TABLE oscillator_samples(exchange,symbol,frame_seconds,"
                       "indicator,end_second,mean,rsi)")
            insert = "INSERT INTO oscillator_samples VALUES ('binance','BTCUSDT',300,'book_imbalance',?,?,?)"
            db.executemany(insert, [(300*i, i/100, None) for i in range(26)])
            db.commit()
            now = datetime.fromtimestamp(7500, UTC)
            self.assertEqual(book_reading(now), (now, 0.25, 100))
            db.execute(insert, (7800, 0.2, 70))
            db.commit()
            self.assertEqual(book_reading(now)[2], 100)
            later = datetime.fromtimestamp(7800, UTC)
            self.assertEqual(book_reading(later), (later, 0.2, 70))
            for boundary in (70, 30):
                self.assertIsNone(Signals(later, later, None, boundary, None).side(later, ConfirmationRule.FLOW))
