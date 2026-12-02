import unittest

from gdo.mira.FirefoxAds import parse_recent


class FirefoxAdsTest(unittest.TestCase):
    def test_only_recent_canonical_ids(self):
        self.assertEqual(['12345678901'], parse_recent(
            b'{"12345678901":95,"abcdefghijk":1,"12345678902":101,"bad":99,"12345678903":true}', 100))
