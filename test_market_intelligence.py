import unittest
import market_intelligence as mi


class MarketIntelligenceTests(unittest.TestCase):
    def test_asset_tags_use_word_boundaries(self):
        article = {"title": "Solana upgrade announced", "summary": "SOL network update", "source": "test", "url": "https://example.com", "published": ""}
        tagged = mi.classify(article)
        self.assertIn("SOL", tagged["assets"])
        self.assertIn("UPGRADE_OR_DEVELOPMENT", tagged["topics"])

    def test_security_and_unlock_news_flag_risk(self):
        article = {"title": "Token unlock after exchange exploit", "summary": "", "source": "test", "url": "https://example.com", "published": ""}
        tagged = mi.classify(article)
        self.assertTrue(tagged["risk_flag"])
        self.assertIn("SECURITY", tagged["topics"])
        self.assertIn("TOKENOMICS", tagged["topics"])

    def test_ambiguous_tone_is_not_forced(self):
        article = {"title": "Bitcoin outlook discussed", "summary": "", "source": "test", "url": "https://example.com", "published": ""}
        tagged = mi.classify(article)
        self.assertEqual(tagged["keyword_context"], "MIXED/UNCLEAR")

    def test_positive_and_negative_keywords_become_mixed(self):
        article = {"title": "ETF approval amid exchange hack", "summary": "", "source": "test", "url": "https://example.com", "published": ""}
        tagged = mi.classify(article)
        self.assertEqual(tagged["keyword_context"], "MIXED — conflicting keywords")


if __name__ == "__main__":
    unittest.main()
