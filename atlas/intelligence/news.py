#!/usr/bin/env python3
"""Daily market-intelligence briefing. Context only; never creates trade signals.

Uses public RSS feeds, Kraken public market data, and Alternative.me Fear & Greed.
No private exchange credentials, paid API, LLM bridge, or order execution.
"""
from __future__ import annotations
import json
import os
import email.utils
import html
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path

OUT = Path("market_context.json")
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 MarketBrief/1.0"
FEEDS = [
    ("CoinDesk", "https://www.coindesk.com/arc/outboundfeeds/rss/"),
    ("Cointelegraph", "https://cointelegraph.com/rss"),
    ("Decrypt", "https://decrypt.co/feed"),
    ("Kraken Blog", "https://blog.kraken.com/feed"),
    ("Federal Reserve Macro", "https://www.federalreserve.gov/feeds/press_monetary.xml"),
    ("BLS Macro", "https://blsmon1.bls.gov/feed/bls_latest.rss"),
]
BLS_CALENDAR_URL = "https://www.bls.gov/schedule/news_release/bls.ics"
MACRO_RELEVANCE_TERMS = (
    "fomc", "federal reserve", "monetary policy", "interest rate",
    "federal funds", "inflation", "consumer price", "cpi", "producer price",
    "ppi", "employment situation", "payroll", "unemployment", "job openings",
    "wages", "economic growth", "gdp", "retail sales",
)
ASSETS = {
    "BTC": ("bitcoin", "btc", "xbt"),
    "ETH": ("ethereum", "ether", "eth"),
    "SOL": ("solana", "sol"),
    "XRP": ("ripple", "xrp"),
    "ADA": ("cardano", "ada"),
    "DOGE": ("dogecoin", "doge"),
    "LINK": ("chainlink", "link"),
    "LTC": ("litecoin", "ltc"),
    "XMR": ("monero", "xmr"),
    "AVAX": ("avalanche", "avax"),
    "DOT": ("polkadot", "dot"),
    "BCH": ("bitcoin cash", "bch"),
    "ETC": ("ethereum classic", "etc"),
    "ATOM": ("cosmos", "atom"),
    "TRX": ("tron", "trx"),
    "XLM": ("stellar", "xlm"),
    "AAVE": ("aave",),
    "UNI": ("uniswap", "uni"),
    "NEAR": ("near protocol", "near"),
    "ALGO": ("algorand", "algo"),
    "MATIC": ("polygon", "matic", "pol"),
    "FIL": ("filecoin", "fil"),
    "INJ": ("injective", "inj"),
    "SUI": ("sui",),
    "APT": ("aptos", "apt"),
    "ARB": ("arbitrum", "arb"),
    "OP": ("optimism",),
    "HBAR": ("hedera", "hbar"),
    "HYPE": ("hyperliquid", "hype"),
    "WLFI": ("world liberty financial", "wlfi"),
    "PEPE": ("pepe",),
    "SHIB": ("shiba inu", "shib"),
    "TON": ("toncoin", "the open network"),
    "MNT": ("mantle", "mnt"),
    "ENA": ("ethena", "ena"),
    "ONDO": ("ondo", "ondo finance"),
}
TOPIC_KEYWORDS = {
    "REGULATION": ("sec", "regulation", "regulatory", "lawsuit", "court", "mica", "ban", "compliance"),
    "SECURITY": ("hack", "exploit", "breach", "stolen", "vulnerability", "attack", "drain", "incident"),
    "LISTING_OR_DELISTING": ("listing", "lists", "listed", "delist", "delisting", "trading support"),
    "TOKENOMICS": ("token unlock", "unlock event", "vesting", "emission", "supply", "burn", "mint", "halving"),
    "UPGRADE_OR_DEVELOPMENT": ("upgrade", "mainnet", "testnet", "hard fork", "fork", "launch", "release", "roadmap"),
    "ETF_OR_INSTITUTIONAL": ("etf", "inflow", "outflow", "institutional", "fund", "treasury", "custody"),
    "MACRO": ("federal reserve", "fed ", "fomc", "inflation", "cpi", "ppi", "jobs report", "treasury yield", "tariff", "recession", "dollar index"),
    "EXCHANGE_OR_LIQUIDITY": ("exchange", "kraken", "coinbase", "binance", "liquidity", "withdrawals suspended", "deposits suspended"),
    "ADOPTION_OR_PARTNERSHIP": ("partnership", "partnered", "adoption", "integration", "payment", "merchant"),
}
RISK_TERMS = ("hack", "exploit", "breach", "lawsuit", "ban", "delist", "delisting",
              "withdrawals suspended", "insolvency", "bankruptcy", "liquidation",
              "token unlock", "unlock", "investigation", "fraud", "outage")
POSITIVE_TERMS = ("approval", "approved", "partnership", "integration", "launch",
                  "upgrade", "inflow", "adoption", "listing", "record high")
NEGATIVE_TERMS = ("hack", "exploit", "breach", "lawsuit", "ban", "delist",
                  "outflow", "withdrawal suspended", "insolvency", "fraud",
                  "investigation", "outage", "liquidation")


def fetch(url, timeout=18):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/rss+xml, application/atom+xml, application/json, */*"})
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return response.read()


def clean_text(value):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", value or "")).strip()


def parse_feed(source, url):
    try:
        root = ET.fromstring(fetch(url))
    except Exception as exc:
        return [], f"{source}: {type(exc).__name__}: {exc}"
    items = []
    for node in root.findall(".//item") + root.findall(".//{http://www.w3.org/2005/Atom}entry"):
        def child(*names):
            for name in names:
                el = node.find(name)
                if el is not None and (el.text or el.attrib.get("href")):
                    return el.text or el.attrib.get("href", "")
            return ""
        title = clean_text(child("title", "{http://www.w3.org/2005/Atom}title"))
        link = child("link", "{http://www.w3.org/2005/Atom}link")
        if not link:
            el = node.find("{http://www.w3.org/2005/Atom}link")
            if el is not None:
                link = el.attrib.get("href", "")
        published = child("pubDate", "published", "updated",
                          "{http://www.w3.org/2005/Atom}published",
                          "{http://www.w3.org/2005/Atom}updated")
        summary = clean_text(child("description", "summary",
                                   "{http://www.w3.org/2005/Atom}summary"))
        if title and link:
            items.append({"source": source, "title": title, "url": link,
                          "published": published, "summary": summary[:450]})
    return items, None


def published_epoch(value):
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp())
    except ValueError:
        try:
            dt = email.utils.parsedate_to_datetime(value)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return int(dt.timestamp())
        except (TypeError, ValueError, OverflowError):
            return None


CRYPTO_RELEVANCE_TERMS = (
    "bitcoin", "ethereum", "cryptocurrency", "crypto", "blockchain",
    "digital asset", "digital currency", "stablecoin", "defi", "web3",
    "coinbase", "binance", "kraken", "monero", "solana", "ripple",
    "cardano", "tokenized", "tokenisation", "tokenization", "altcoin",
    "cryptoquant", "onchain", "on-chain", "xrp", "btc", "xbt", "eth",
    "sol", "xmr", "ada", "doge", "link", "avax", "dot", "bch",
    "etc", "atom", "trx", "xlm", "aave", "uniswap", "near protocol",
    "algorand", "filecoin", "injective", "sui", "aptos", "arbitrum",
    "optimism", "hedera", "hyperliquid", "hype", "world liberty financial",
)


def has_phrase(text, phrase):
    return re.search(r"(?<![a-z0-9])" + re.escape(phrase.lower()) + r"(?![a-z0-9])", text) is not None


def is_crypto_relevant(article):
    text = (article["title"] + " " + article["summary"]).lower()
    if any(has_phrase(text, term) for term in CRYPTO_RELEVANCE_TERMS):
        return True
    if "macro" in article.get("source", "").lower():
        return any(has_phrase(text, term) for term in MACRO_RELEVANCE_TERMS)
    return False


def classify(article):
    text = (article["title"] + " " + article["summary"]).lower()
    topics = [name for name, words in TOPIC_KEYWORDS.items()
              if any(has_phrase(text, w) for w in words)]
    if "macro" in article.get("source", "").lower() and "MACRO" not in topics:
        topics.append("MACRO")
    assets = []
    for symbol, aliases in ASSETS.items():
        for alias in aliases:
            if re.search(r"(?<![a-z0-9])" + re.escape(alias.lower()) + r"(?![a-z0-9])", text):
                assets.append(symbol)
                break
    risk = any(has_phrase(text, w) for w in RISK_TERMS)
    positive = any(has_phrase(text, w) for w in POSITIVE_TERMS)
    negative = any(has_phrase(text, w) for w in NEGATIVE_TERMS)
    # This is keyword triage, not a model's estimate of price impact.
    tone = "MIXED/UNCLEAR"
    if negative and not positive:
        tone = "POTENTIALLY NEGATIVE — verify source and details"
    elif positive and not negative:
        tone = "POTENTIALLY POSITIVE — verify source and details"
    elif positive and negative:
        tone = "MIXED — conflicting keywords"
    epoch = published_epoch(article.get("published", ""))
    age_hours = (time.time() - epoch) / 3600.0 if epoch is not None else None
    sponsored = any(word in text for word in ("sponsored", "commissioned", "paid partnership", "press release"))
    article.update({"topics": topics, "assets": assets, "risk_flag": risk,
                    "keyword_context": tone, "published_epoch": epoch,
                    "age_hours": round(age_hours, 1) if age_hours is not None else None,
                    "sponsored_or_press_release_flag": sponsored})
    return article


def parse_fomc_meeting_text(text, year, today=None):
    """Extract scheduled FOMC meeting dates from the Fed's official calendar text."""
    today = today or datetime.now(timezone.utc).date()
    months = {name: index for index, name in enumerate(
        ("January", "February", "March", "April", "May", "June",
         "July", "August", "September", "October", "November", "December"), 1)}
    start_marker = f"{year} FOMC Meetings"
    start = text.find(start_marker)
    if start < 0:
        return []
    end = text.find(f"{year - 1} FOMC Meetings", start + len(start_marker))
    section = text[start + len(start_marker):end if end >= 0 else None]
    pattern = re.compile(r"\b(" + "|".join(months) + r")\s+(\d{1,2})(?:\s*[-–]\s*(\d{1,2}))?")
    events = []
    for match in pattern.finditer(section):
        month = months[match.group(1)]
        first_day = int(match.group(2))
        last_day = int(match.group(3) or match.group(2))
        try:
            start_date = datetime(year, month, first_day).date()
            end_date = datetime(year, month, last_day).date()
        except ValueError:
            continue
        # Keep every still-upcoming meeting in the requested calendar year.
        # The caller can decide how far ahead to display events.
        if end_date >= today:
            events.append({
                "date": start_date.isoformat(),
                "end_date": end_date.isoformat(),
                "timezone_note": "Official Federal Reserve meeting dates; decision/press-conference timing varies",
                "title": "Federal Open Market Committee (FOMC) meeting",
                "url": "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm",
            })
    return events


def upcoming_fomc_events():
    try:
        raw = html.unescape(fetch("https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm").decode("utf-8", errors="replace"))
        plain = clean_text(raw)
        year = datetime.now(timezone.utc).year
        events = parse_fomc_meeting_text(plain, year)
        if events:
            return events
        # The live Fed page is occasionally rendered without its calendar text
        # to automated clients. Use only the published 2026 meeting date below,
        # and only during 2026; never extrapolate it into a future year.
        if year == 2026:
            return parse_fomc_meeting_text(
                "2026 FOMC Meetings December 8-9 2025 FOMC Meetings",
                year,
            )
        return []
    except Exception as exc:
        return [{"unavailable": f"Federal Reserve calendar: {type(exc).__name__}: {exc}"}]


class BLSHTMLTableParser(HTMLParser):
    """Extract table rows from the public BLS annual release schedule."""
    def __init__(self):
        super().__init__()
        self.rows = []
        self._row = None
        self._cell = None

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._cell is not None:
            self._row.append(" ".join(self._cell))
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if self._row:
                self.rows.append(self._row)
            self._row = None


def parse_bls_schedule_html(raw, days=10, today=None, source_url="https://www.bls.gov/schedule/"):
    """Parse dated release rows from the official BLS annual HTML schedule."""
    today = today or datetime.now(timezone.utc).date()
    parser = BLSHTMLTableParser()
    parser.feed(raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else raw)
    months = "January|February|March|April|May|June|July|August|September|October|November|December"
    date_pattern = re.compile(
        r"\b(?:(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)\s*,?\s*)?"
        r"(" + months + r")\s+(\d{1,2}),?\s+(20\d{2})\b", re.I
    )
    time_pattern = re.compile(r"\b(\d{1,2}:\d{2}\s*[AP]M)\b", re.I)
    events = []
    for cells in parser.rows:
        row_text = clean_text(" ".join(cells))
        date_match = date_pattern.search(row_text)
        time_match = time_pattern.search(row_text)
        if not date_match or not time_match:
            continue
        try:
            release_date = datetime.strptime(
                f"{date_match.group(1)} {date_match.group(2)} {date_match.group(3)}",
                "%B %d %Y"
            ).date()
            release_time = datetime.strptime(time_match.group(1).upper().replace(" ", ""), "%I:%M%p").time()
        except ValueError:
            continue
        days_ahead = (release_date - today).days
        if not 0 <= days_ahead <= days:
            continue
        title = clean_text((row_text[:date_match.start()] + " " +
                            row_text[date_match.end():time_match.start()] + " " +
                            row_text[time_match.end():]).strip(" ,-|"))
        if not title:
            continue
        events.append({
            "date": datetime.combine(release_date, release_time).isoformat(),
            "timezone_note": "BLS published release time (US Eastern)",
            "title": title,
            "url": source_url,
            "source": "Bureau of Labor Statistics official annual schedule",
        })
    events.sort(key=lambda item: item["date"])
    return events[:20]


def upcoming_bls_events(days=10):
    """Use BLS iCalendar first, then its public annual HTML schedule if iCal is blocked."""
    errors = []
    try:
        raw = fetch(BLS_CALENDAR_URL).decode("utf-8", errors="replace")
        raw = raw.replace("\r\n ", "").replace("\n ", "")
        events, current = [], {}
        for line in raw.splitlines():
            if line == "BEGIN:VEVENT":
                current = {}
            elif line == "END:VEVENT":
                summary = current.get("SUMMARY", "BLS economic release")
                date_raw = current.get("DTSTART", "")
                date_value = date_raw.split(":", 1)[-1]
                try:
                    if "T" in date_value:
                        dt = datetime.strptime(date_value[:15], "%Y%m%dT%H%M%S")
                    else:
                        dt = datetime.strptime(date_value[:8], "%Y%m%d")
                    days_ahead = (dt.date() - datetime.now(timezone.utc).date()).days
                    if 0 <= days_ahead <= days:
                        events.append({"date": dt.isoformat(), "timezone_note": "BLS calendar local release time (normally US Eastern)",
                                       "title": summary, "url": current.get("URL", BLS_CALENDAR_URL)})
                except ValueError:
                    pass
                current = {}
            elif ":" in line and current is not None:
                key, value = line.split(":", 1)
                current[key.split(";", 1)[0]] = value
        events.sort(key=lambda x: x["date"])
        if events:
            return events[:20]
    except Exception as exc:
        errors.append(f"iCalendar: {type(exc).__name__}: {str(exc)[:160]}")

    now = datetime.now(timezone.utc)
    year = now.year
    for target_year in (year, year + 1):
        url = f"https://www.bls.gov/schedule/{target_year}/"
        try:
            raw = fetch(url)
            events = parse_bls_schedule_html(raw, days=days, source_url=url)
            if events:
                return events
        except Exception as exc:
            errors.append(f"HTML {target_year}: {type(exc).__name__}: {str(exc)[:160]}")

    # BLS also publishes the same official monthly schedules on blsmon1.bls.gov.
    # This mirror can remain reachable when the primary www host blocks CI runners.
    mirror_events = []
    for offset in (0, 1):
        month_index = now.month - 1 + offset
        target_year = now.year + month_index // 12
        target_month = month_index % 12 + 1
        url = f"https://blsmon1.bls.gov/schedule/{target_year}/{target_month:02d}_sched_list.htm"
        try:
            raw = fetch(url)
            mirror_events.extend(parse_bls_schedule_html(raw, days=days, source_url=url))
        except Exception as exc:
            errors.append(f"Mirror {target_year}-{target_month:02d}: {type(exc).__name__}: {str(exc)[:160]}")
    if mirror_events:
        unique = { (event["date"], event["title"]): event for event in mirror_events }
        return sorted(unique.values(), key=lambda event: event["date"])[:20]
    if not errors:
        errors.append("No upcoming BLS events found in the official calendars.")
    return [{"unavailable": "; ".join(errors)}]


def kraken_market():
    url = "https://api.kraken.com/0/public/Ticker?pair=XXBTZUSD,XETHZUSD,SOLUSD"
    payload = json.loads(fetch(url))
    if payload.get("error"):
        raise RuntimeError("; ".join(payload["error"]))
    result = payload["result"]
    market = {}
    for key, value in result.items():
        # Kraken ticker response includes last, 24h open and quote volume.
        last = float(value["c"][0])
        opening = float(value["o"])
        volume_base = float(value["v"][1])
        market[key] = {
            "last": last,
            "change_24h_pct": round((last / opening - 1) * 100, 2) if opening else None,
            "volume_24h_base": volume_base,
            "vwap_24h": float(value["p"][1]),
        }
    return market


def fear_greed():
    try:
        data = json.loads(fetch("https://api.alternative.me/fng/?limit=1&format=json"))
        row = data["data"][0]
        return {"value": int(row["value"]), "classification": row["value_classification"],
                "timestamp": row["timestamp"]}
    except Exception as exc:
        return {"unavailable": f"{type(exc).__name__}: {exc}"}


def telegram_notifications_enabled():
    return os.getenv("ATLAS_INTEL_TELEGRAM", "1").strip().lower() in {"1", "true", "yes", "on"}


def telegram(message):
    token, chat = os.getenv("TG_TOKEN", "").strip(), os.getenv("TG_CHAT_ID", "").strip()
    if not token or not chat:
        print("Telegram secrets absent; briefing written to JSON only.")
        return False
    data = urllib.parse.urlencode({"chat_id": chat, "text": message, "disable_web_page_preview": "true"}).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=data)
    with urllib.request.urlopen(req, timeout=20) as response:
        result = json.loads(response.read())
    if not result.get("ok"):
        raise RuntimeError("Telegram did not confirm delivery")
    return True


def make_brief(context):
    lines = ["A.T.L.A.S. DAILY MARKET INTELLIGENCE — CONTEXT ONLY",
             context["generated_utc"], "",
             "MARKET SNAPSHOT (Kraken public spot; not a forecast)"]
    for pair, row in context["market"].items():
        lines.append(f"{pair}: {row['last']:,.6g} | 24h {row['change_24h_pct']:+.2f}% | 24h base volume {row['volume_24h_base']:,.0f}")
    fg = context["fear_greed"]
    if "value" in fg:
        lines.append(f"Fear & Greed: {fg['value']}/100 ({fg['classification']})")
    else:
        lines.append("Fear & Greed: unavailable")
    lines += ["", "UPCOMING US MACRO RELEASES (BLS; times shown in source calendar)"]
    events = context.get("macro_calendar", [])
    available_events = [event for event in events if "unavailable" not in event]
    unavailable = [event["unavailable"] for event in events if "unavailable" in event]
    if available_events:
        for event in available_events[:8]:
            date_label = event["date"] + (f" to {event['end_date']}" if event.get("end_date") else "")
            lines.append(f"- {date_label} — {event['title']} ({event['timezone_note']})")
    else:
        lines.append("No upcoming official macro events were retrieved.")
    if unavailable:
        lines.append("Calendar source warning: " + "; ".join(unavailable))
    lines += ["", "WHAT'S MOVING THE NEWS"]
    for item in context["articles"][:10]:
        tags = ",".join(item["assets"]) if item["assets"] else "MARKET"
        topics = ",".join(item["topics"][:2]) if item["topics"] else "GENERAL"
        flag = " | RISK REVIEW" if item["risk_flag"] else ""
        lines.append(f"- [{tags}] [{topics}]{flag} {item['title']} — {item['source']}\n  {item['url']}")
    if not context["articles"]:
        lines.append("No headlines were retrieved. Do not interpret this as a quiet market.")
    lines += ["", "DAILY READ-THROUGH",
              "Headlines are keyword-tagged, not independently verified or scored for price impact.",
              "Check primary sources and timestamps before acting. A missing headline is not proof that no event exists.",
              "This briefing does NOT create, approve, or cancel a trade. Technical setup and risk rules remain separate."]
    return "\n".join(lines)


def fresh_context_for_silent_refresh(path, now=None):
    """Reuse a healthy recent context only for silent, near-duplicate refreshes."""
    if not path.exists():
        return False
    try:
        context = json.loads(path.read_text())
        if not isinstance(context, dict) or context.get("feed_errors") != []:
            return False
        if (not isinstance(context.get("market"), dict) or not context["market"]
                or not isinstance(context.get("fear_greed"), dict)
                or "value" not in context["fear_greed"]
                or not isinstance(context.get("macro_calendar"), list)
                or not isinstance(context.get("articles"), list)
                or any(not isinstance(event, dict) or "unavailable" in event
                       for event in context["macro_calendar"])):
            return False
        timestamp = datetime.fromisoformat(context["generated_utc"].replace("Z", "+00:00"))
        if timestamp.tzinfo is None:
            return False
        now = now or datetime.now(timezone.utc)
        return 0 <= (now - timestamp).total_seconds() <= 600
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return False


def main():
    if not telegram_notifications_enabled() and fresh_context_for_silent_refresh(OUT):
        print("A.T.L.A.S. recent healthy market context reused (silent refresh only).")
        return
    all_articles, errors = [], []
    for source, url in FEEDS:
        rows, error = parse_feed(source, url)
        all_articles.extend(rows)
        if error:
            errors.append(error)
    seen, unique = set(), []
    for item in all_articles:
        key = re.sub(r"[^a-z0-9]", "", item["title"].lower())
        if key and key not in seen:
            seen.add(key)
            # Keep general technology/business stories out unless they have a clear
            # crypto, blockchain, exchange, macro-to-crypto, or tracked-asset link.
            if not is_crypto_relevant(item):
                continue
            article = classify(item)
            # Do not silently present old stories as today's news.
            if article["age_hours"] is None or article["age_hours"] <= 36:
                unique.append(article)
    unique.sort(key=lambda x: (
        not x["risk_flag"],
        x["age_hours"] is None,
        x["age_hours"] if x["age_hours"] is not None else 9999,
    ))
    # Keep a rolling one-day digest; feed timestamps are publisher-supplied.
    context = {
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "market": {},
        "fear_greed": fear_greed(),
        "macro_calendar": upcoming_bls_events() + upcoming_fomc_events(),
        "articles": unique[:80],
        "freshness_window_hours": 36,
        "feed_errors": errors,
        "method": "RSS headlines/short summaries + rule-based entity/topic tagging + public market snapshot. No LLM sentiment, no trade decisions.",
    }
    try:
        context["market"] = kraken_market()
    except Exception as exc:
        errors.append(f"Kraken market snapshot: {type(exc).__name__}: {exc}")
        context["feed_errors"] = errors
    OUT.write_text(json.dumps(context, indent=2, ensure_ascii=False))
    message = make_brief(context)
    print(message)
    # The workflow may refresh this context on every scan. Keep the research
    # feed current without flooding Telegram with repeated full briefings.
    notify = telegram_notifications_enabled()
    if not notify:
        print("Telegram market briefing disabled by ATLAS_INTEL_TELEGRAM; dated context was saved.")
        return
    try:
        telegram(message[:3900])
    except Exception as exc:
        # The context JSON is already persisted; Telegram delivery must not fail the data job.
        print(f"WARNING: market briefing saved, but Telegram delivery failed: {type(exc).__name__}: {str(exc)[:160]}")


if __name__ == "__main__":
    main()
