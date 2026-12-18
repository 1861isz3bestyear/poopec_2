import json
from unittest import TestCase
from unittest.mock import PropertyMock, patch

from poopec_2.client import BybitLiveClient, BybitTimestampError


class BybitTimeTest(TestCase):
    def test_expired_read_uses_exchange_clock_for_retry_and_following_request(self):
        client = BybitLiveClient("key", "secret")
        expired = {"retCode": 10002, "retMsg": "server_timestamp[1797400132934]"}
        success = {"retCode": 0, "result": {}}
        with (
            patch.object(client.session, "request") as transport,
            patch("poopec_2.client.monotonic_ns", side_effect=[0, 1000000, 5000000000]),
        ):
            response = transport.return_value.__enter__.return_value
            response.status_code = 200
            type(response).text = PropertyMock(side_effect=map(json.dumps, [expired, success, success]))
            client._request("GET", "/v5/position/list")
            client._request("GET", "/v5/position/list")
        stamps = [call.kwargs["headers"]["X-BAPI-TIMESTAMP"] for call in transport.call_args_list]
        self.assertEqual(stamps[1:], ["1797400132935", "1797400137934"])

    def test_timestamp_rejection_does_not_repeat_order(self):
        client = BybitLiveClient("key", "secret")
        with (
            patch.object(client.session, "request") as transport,
            self.assertRaises(BybitTimestampError),
        ):
            response = transport.return_value.__enter__.return_value
            response.status_code = 200
            response.text = json.dumps({"retCode": 10002, "time": 123})
            client._request("POST", "/v5/order/create")
        transport.assert_called_once()
