import unittest
from unittest.mock import patch

from atlas.intelligence import news as mi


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

    def test_old_headline_age_is_detected(self):
        epoch = mi.published_epoch("Wed, 26 Nov 2026 10:00:00 GMT")
        self.assertIsNotNone(epoch)
        self.assertGreater(epoch, 0)

    def test_unrelated_gaming_unlock_story_is_excluded(self):
        article = {"title": "GTA modders unlock higher frame rates", "summary": "Unofficial PC port adds multiplayer", "source": "test", "url": "https://example.com", "published": ""}
        self.assertFalse(mi.is_crypto_relevant(article))

    def test_crypto_security_story_is_relevant_and_risk_flagged(self):
        article = {"title": "Binance restores withdrawals after crypto exchange hack", "summary": "Customer withdrawals are fully restored", "source": "test", "url": "https://example.com", "published": ""}
        self.assertTrue(mi.is_crypto_relevant(article))
        self.assertTrue(mi.classify(article)["risk_flag"])

    def test_sec_substring_does_not_create_regulation_topic(self):
        article = {"title": "Crypto market recovers in second session", "summary": "", "source": "test", "url": "https://example.com", "published": ""}
        self.assertNotIn("REGULATION", mi.classify(article)["topics"])

    def test_official_macro_headlines_are_kept_as_macro_context(self):
        article = {"title": "Federal Reserve monetary policy decision", "summary": "Interest rate decision and inflation outlook", "source": "Federal Reserve Macro", "url": "https://example.com", "published": ""}
        self.assertTrue(mi.is_crypto_relevant(article))
        self.assertIn("MACRO", mi.classify(article)["topics"])

    def test_fomc_calendar_parser_extracts_upcoming_meeting(self):
        sample = "2026 FOMC Meetings January 27-28 Statement February 17-18 March 17-18 April 28-29 June 16-17 July 28-29 September 15-16 October 27-28 December 8-9 2025 FOMC Meetings"
        rows = mi.parse_fomc_meeting_text(sample, 2026, today=__import__("datetime").date(2026, 1, 1))
        self.assertEqual(len(rows), 9)
        self.assertEqual(rows[-1]["date"], "2026-12-08")
        self.assertEqual(rows[-1]["end_date"], "2026-12-09")

    def test_bls_news_feed_uses_official_mirror_host(self):
        feed = next(url for source, url in mi.FEEDS if source == "BLS Macro")
        self.assertEqual(feed, "https://blsmon1.bls.gov/feed/bls_latest.rss")

    def test_bls_html_schedule_parser_extracts_upcoming_release(self):
        from datetime import datetime, timedelta, timezone
        release_day = datetime.now(timezone.utc).date() + timedelta(days=1)
        date_text = release_day.strftime("%B %d, %Y")
        html = ("<table><tr><td>Tuesday, " + date_text +
                "</td><td>08:30 AM</td><td>Employment Situation for November 2026</td></tr></table>")
        rows = mi.parse_bls_schedule_html(html, days=2)
        self.assertEqual(len(rows), 1)
        self.assertIn("Employment Situation", rows[0]["title"])
        self.assertEqual(rows[0]["date"][:10], release_day.isoformat())

    def test_bls_calendar_uses_official_mirror_when_primary_hosts_are_blocked(self):
        from datetime import datetime, timedelta, timezone
        release_day = datetime.now(timezone.utc).date() + timedelta(days=1)
        date_text = release_day.strftime("%A, %B %d, %Y")
        html = ("<table><tr><td>" + date_text +
                "</td><td>08:30 AM</td><td>Consumer Price Index for November 2026</td></tr></table>").encode()
        with patch.object(mi, "fetch", side_effect=[
            OSError("primary iCal 403"), OSError("primary annual 403"),
            OSError("primary next-year 403"), html
        ]):
            rows = mi.upcoming_bls_events(days=2)
        self.assertEqual(len(rows), 1)
        self.assertIn("Consumer Price Index", rows[0]["title"])
        self.assertIn("blsmon1.bls.gov", rows[0]["url"])

    def test_bls_calendar_falls_back_to_html_when_ical_is_blocked(self):
        from datetime import datetime, timedelta, timezone
        release_day = datetime.now(timezone.utc).date() + timedelta(days=1)
        date_text = release_day.strftime("%B %d, %Y")
        html = ("<table><tr><td>" + date_text +
                "</td><td>10:00 AM</td><td>Job Openings and Labor Turnover Survey</td></tr></table>").encode()
        with patch.object(mi, "fetch", side_effect=[OSError("403 Forbidden"), html]):
            rows = mi.upcoming_bls_events(days=2)
        self.assertEqual(len(rows), 1)
        self.assertIn("Job Openings", rows[0]["title"])

    def test_telegram_briefing_can_be_disabled_without_disabling_context(self):
        with patch.dict("os.environ", {"ATLAS_INTEL_TELEGRAM": "0"}):
            self.assertFalse(mi.telegram_notifications_enabled())
        with patch.dict("os.environ", {"ATLAS_INTEL_TELEGRAM": "true"}):
            self.assertTrue(mi.telegram_notifications_enabled())

    def test_sponsored_content_is_flagged(self):
        article = {"title": "Commissioned: project announces partnership", "summary": "", "source": "test", "url": "https://example.com", "published": ""}
        tagged = mi.classify(article)
        self.assertTrue(tagged["sponsored_or_press_release_flag"])

    def test_positive_and_negative_keywords_become_mixed(self):
        article = {"title": "ETF approval amid exchange hack", "summary": "", "source": "test", "url": "https://example.com", "published": ""}
        tagged = mi.classify(article)
        self.assertEqual(tagged["keyword_context"], "MIXED — conflicting keywords")

    def test_bls_ical_continuation_lines_are_unfolded(self):
        from datetime import datetime, timedelta, timezone
        event_day = (datetime.now(timezone.utc).date() + timedelta(days=1)).strftime("%Y%m%d")
        ics = (
            "BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\n"
            + "DTSTART;VALUE=DATE:" + event_day + "\r\n"
            + "SUMMARY:Consumer Price Index rele\r\n ase and employment data\r\n"
            + "URL:https://www.bls.gov/example\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
        )
        with patch.object(mi, "fetch", return_value=ics.encode("utf-8")):
            events = mi.upcoming_bls_events(days=2)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["title"], "Consumer Price Index release and employment data")

if __name__ == "__main__":
    unittest.main()
