import os
from datetime import UTC, datetime
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from poopec_2.book_history import book_reading, record_depth


class HistoricalBookTest(TestCase):
    def test_isolated_history_survives_reopen_and_rejects_gaps(self):
        state = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, XDG_STATE_HOME=state))
        session = Mock()
        response = session.get.return_value

        def sample(second, quantity):
            response.json.return_value = {"E": second * 1000,
                                          "bids": [["99", str(quantity)]],
                                          "asks": [["101", "1"]]}
            record_depth(session)

        for i in range(26):
            sample(300*i, 1+i)
        sample(7500, 1)  # duplicate slot
        end = datetime.fromtimestamp(7800, UTC)
        self.assertEqual(book_reading(end), (end, 25/27, 100))
        sample(7800, 1)
        sample(7805, 3)
        later = datetime.fromtimestamp(8100, UTC)
        self.assertEqual(book_reading(later)[1], 0.25)
        self.assertLess(book_reading(later)[2], 100)
        sample(8400, 3)
        with self.assertRaisesRegex(ValueError, "15 recorded"):
            book_reading(datetime.fromtimestamp(8700, UTC))

    def test_archive_preload_enables_first_closed_live_bar(self):
        import io
        from contextlib import closing
        from zipfile import ZipFile
        from poopec_2.book_archive import preload
        from poopec_2.book_history import database

        state = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, XDG_STATE_HOME=state))
        now = datetime.fromtimestamp(86400 + 300, UTC)
        content = io.BytesIO()
        with ZipFile(content, "w") as archive:
            rows = ["timestamp,percentage,depth,notional"]
            for i in range(15):
                stamp = datetime.fromtimestamp(i*300, UTC).strftime("%Y-%m-%d %H:%M:%S")
                rows.extend([f"{stamp},-3,{i+1},0", f"{stamp},3,1,0"])
            archive.writestr("BTCUSDT-bookDepth-1970-01-01.csv", "\n".join(rows))
        session = Mock()
        session.get.return_value.content = content.getvalue()
        with closing(database()) as db, db:
            preload(session, now, db)
            preload(session, now, db)
            session.get.assert_called_once()
            with self.assertRaises(ValueError):
                book_reading(now)
            db.execute("INSERT INTO bars VALUES (?, 0.1, 1, 0)", (int(now.timestamp()),))
        self.assertEqual(book_reading(now), (now, 0.1, 100))
