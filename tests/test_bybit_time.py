from unittest import TestCase
from unittest.mock import patch

from poopec_2.client import BybitLiveClient, BybitTimestampError


class BybitTimeTest(TestCase):
    def test_expired_read_uses_exchange_clock_for_retry_and_following_request(self):
        client = BybitLiveClient("key", "secret")
        expired = {"retCode": 10002, "retMsg": "server_timestamp[1797400132934]"}
        success = {"retCode": 0, "result": {}}
        with (
            patch("poopec_2.client.open_http") as transport,
            patch("poopec_2.client._decode_response", side_effect=[expired, success, success]),
            patch("poopec_2.client.monotonic_ns", side_effect=[0, 1000000, 5000000000]),
        ):
            client._request("GET", "/v5/position/list")
            client._request("GET", "/v5/position/list")
        stamps = [call.args[0].get_header("X-bapi-timestamp") for call in transport.call_args_list]
        self.assertEqual(stamps[1:], ["1797400132935", "1797400137934"])

    def test_timestamp_rejection_does_not_repeat_order(self):
        client = BybitLiveClient("key", "secret")
        with (
            patch("poopec_2.client.open_http") as transport,
            patch("poopec_2.client._decode_response", return_value={"retCode": 10002, "time": 123}),
            self.assertRaises(BybitTimestampError),
        ):
            client._request("POST", "/v5/order/create")
        transport.assert_called_once()
