import unittest
from market_briefing import classify_headline, parse_date

class MarketBriefingTests(unittest.TestCase):
    def test_coin_specific_headline_tags_coin(self):
        tags, tone = classify_headline("Solana launches major network upgrade")
        self.assertIn("SOL", tags)
        self.assertIn("positive", tone)
    def test_macro_headline_is_tagged_separately(self):
        tags, _ = classify_headline("Federal Reserve signals interest rate decision")
        self.assertIn("MACRO / REGULATION", tags)
    def test_security_incident_gets_negative_wording(self):
        tags, tone = classify_headline("Ethereum protocol hit by exploit after breach")
        self.assertIn("ETH", tags)
        self.assertIn("negative", tone)
    def test_generic_headline_does_not_invent_coin(self):
        tags, _ = classify_headline("Crypto markets remain quiet this weekend")
        self.assertEqual(tags, ["GENERAL CRYPTO"])
    def test_date_parser_handles_rss_date(self):
        dt = parse_date("Fri, 28 Nov 2026 10:00:00 +0000")
        self.assertEqual(dt.year, 2026)
        self.assertEqual(dt.month, 11)

if __name__ == "__main__":
    unittest.main()
