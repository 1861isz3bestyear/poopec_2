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
        with self.assertRaisesRegex(ValueError, "26 recorded"):
            book_reading(datetime.fromtimestamp(8700, UTC))
