import unittest

from poopec_2.fan import same_sector


class FanTest(unittest.TestCase):
    def test_dynamic_rays_and_endpoints(self):
        import math
        fans = [dict(anchorTimeMs=0, anchorPrice=100, confirmedAtMs=60000,
                     slopesLogPerMinute=[math.log(2)])]
        self.assertTrue(same_sector(fans, 99, 201, 59999))
        self.assertFalse(same_sector(fans, 195, 205, 60000))
        self.assertFalse(same_sector(fans, 205, 195, 60000))
        self.assertTrue(same_sector(fans, 195, 200, 60000))
        self.assertTrue(same_sector(fans, 195, 205, 120000))
