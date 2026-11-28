#!/usr/bin/env python3
"""Daily crypto market/news briefing. Context only; never generates trade signals."""
import json, os, re, urllib.parse, urllib.request, xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from email.utils import parsedate_to_datetime

KRAKEN = "https://api.kraken.com/0/public/"
STATE = Path("market_briefing_state.json")
FEEDS = [
    ("CoinDesk", "https://www.coindesk.com/arc/outboundfeeds/rss/"),
    ("Cointelegraph", "https://cointelegraph.com/rss"),
    ("CryptoSlate", "https://cryptoslate.com/feed/"),
    ("Bitcoin.com", "https://news.bitcoin.com/feed/"),
]
COINS = {
    "BTC": ("BITCOIN",), "ETH": ("ETHEREUM", "ETHER"), "SOL": ("SOLANA",),
    "XRP": ("RIPPLE",), "ADA": ("CARDANO",), "DOGE": ("DOGECOIN",),
    "LINK": ("CHAINLINK",), "AVAX": ("AVALANCHE",), "DOT": ("POLKADOT",),
    "LTC": ("LITECOIN",), "XMR": ("MONERO",), "BNB": ("BINANCE COIN",),
    "SUI": ("SUI NETWORK",), "TRX": ("TRON",), "BCH": ("BITCOIN CASH",),
}
POSITIVE = ("approval", "approved", "adoption", "launch", "partnership", "inflow",
            "inflows", "upgrade", "integration", "surge", "rally", "bullish", "wins")
NEGATIVE = ("hack", "exploit", "lawsuit", "sued", "ban", "banned", "outflow",
            "outflows", "liquidation", "investigation", "breach", "crash", "plunge",
            "bearish", "shutdown", "insolvency", "fraud")
MACRO = ("federal reserve", "fed ", "interest rate", "rates", "inflation", "cpi",
         "ppi", "jobs report", "unemployment", "treasury", "tariff", "sanctions",
         "sec ", "regulation", "regulatory", "election", "geopolitical", "oil price",
         "dollar", "bond yield")
MAX_AGE_HOURS = 36


def fetch(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": "MarketContextBrief/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return response.read()


def clean_text(value):
    return re.sub(r"\\s+", " ", value or "").strip()


def parse_date(value):
    if not value:
        return None
    try:
        dt = parsedate_to_datetime(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
        except Exception:
            return None


def classify_headline(title):
    text = " " + re.sub(r"[^a-z0-9 ]", " ", title.lower()) + " "
    coins = []
    for symbol, aliases in COINS.items():
        terms = (symbol,) + aliases
        if any(re.search(r"\\b" + re.escape(term.lower()) + r"\\b", text) for term in terms):
            coins.append(symbol)
    macro = any(term in text for term in MACRO)
    pos = sum(term in text for term in POSITIVE)
    neg = sum(term in text for term in NEGATIVE)
    tone = "positive wording" if pos > neg else "negative wording" if neg > pos else "mixed/unclear wording"
    tags = []
    if coins: tags.append(",".join(coins))
    if macro: tags.append("MACRO / REGULATION")
    if not tags: tags.append("GENERAL CRYPTO")
    return tags, tone


def read_feed(source, url, now):
    root = ET.fromstring(fetch(url))
    items = root.findall(".//item")
    if not items:
        items = root.findall(".//{http://www.w3.org/2005/Atom}entry")
    out = []
    for item in items:
        def get(tag):
            node = item.find(tag)
            if node is None:
                node = item.find("{http://www.w3.org/2005/Atom}" + tag)
            return clean_text(node.text if node is not None else "")
        title, link = get("title"), get("link")
        if not link:
            node = item.find("{http://www.w3.org/2005/Atom}link")
            link = node.attrib.get("href", "") if node is not None else ""
        guid = get("guid") or get("id") or link or title
        pub = parse_date(get("pubDate") or get("published") or get("updated"))
        if not title or not link:
            continue
        if pub and (now - pub).total_seconds() > MAX_AGE_HOURS * 3600:
            continue
        tags, tone = classify_headline(title)
        out.append({"source": source, "title": title, "link": link, "guid": guid,
                    "published": pub.isoformat() if pub else "time unknown",
                    "timestamp": pub.timestamp() if pub else 0,
                    "tags": tags, "tone": tone})
    return out


def kraken(endpoint, params=None):
    url = KRAKEN + endpoint
    if params: url += "?" + urllib.parse.urlencode(params)
    payload = json.loads(fetch(url).decode())
    if payload.get("error"): raise RuntimeError("; ".join(payload["error"]))
    return payload["result"]


def market_snapshot():
    pairs = kraken("AssetPairs")
    by_alt = {v.get("altname"): k for k, v in pairs.items()}
    wanted = ["XBTUSD", "ETHUSD", "SOLUSD", "XRPUSD", "ADAUSD",
              "DOGEUSD", "LINKUSD", "AVAXUSD", "LTCUSD", "XMRUSD"]
    keys = [by_alt[x] for x in wanted if x in by_alt]
    reverse = {v: k for k, v in by_alt.items()}
    result = kraken("Ticker", {"pair": ",".join(keys)})
    rows = []
    for key, row in result.items():
        try:
            last, opening = float(row["c"][0]), float(row["o"])
            rows.append({"pair": reverse.get(key, key),
                         "change": (last / opening - 1) * 100 if opening else 0,
                         "volume": last * float(row["v"][1])})
        except (ValueError, KeyError, TypeError, IndexError):
            pass
    return sorted(rows, key=lambda x: x["volume"], reverse=True)


def btc_regime():
    pairs = kraken("AssetPairs")
    pair = next((k for k, v in pairs.items() if v.get("altname") == "XBTUSD"), None)
    if not pair: return "unavailable"
    result = kraken("OHLC", {"pair": pair, "interval": 1440})
    key = next((k for k in result if k != "last"), None)
    closes = [float(row[4]) for row in result[key][:-1]] if key else []
    def ema(period):
        if len(closes) < period: return None
        a, value = 2 / (period + 1), sum(closes[:period]) / period
        for close in closes[period:]: value = a * close + (1-a) * value
        return value
    e20, e50, e200 = ema(20), ema(50), ema(200)
    if e200 is None: return "insufficient daily history"
    if closes[-1] > e200 and e20 > e50: return "BULLISH ALIGNMENT: BTC above EMA200 and EMA20 above EMA50"
    if closes[-1] < e200 and e20 < e50: return "BEARISH ALIGNMENT: BTC below EMA200 and EMA20 below EMA50"
    return "MIXED / TRANSITION: BTC daily trend is not aligned"


def build_briefing():
    now = datetime.now(timezone.utc)
    state = {}
    if STATE.exists():
        try: state = json.loads(STATE.read_text())
        except Exception: pass
    errors, items = [], []
    for source, url in FEEDS:
        try: items.extend(read_feed(source, url, now))
        except Exception as exc: errors.append(source + ": " + type(exc).__name__)
    unique = {x["guid"]: x for x in items}
    items = sorted(unique.values(), key=lambda x: x["timestamp"], reverse=True)
    old = set(state.get("sent_guids", []))
    fresh = [x for x in items if x["guid"] not in old]
    chosen = (fresh if fresh else items)[:12]
    market, regime = [], "unavailable"
    try: market = market_snapshot()
    except Exception as exc: errors.append("Kraken ticker: " + type(exc).__name__)
    try: regime = btc_regime()
    except Exception as exc: errors.append("BTC regime: " + type(exc).__name__)

    lines = ["DAILY CRYPTO MARKET BRIEFING",
             now.strftime("%Y-%m-%d %H:%M UTC"), "",
             "MARKET BACKDROP — KRAKEN PUBLIC DATA", regime]
    if market:
        lines.append("Liquid USD markets — 24h change / 24h quote volume:")
        for x in market[:8]:
            lines.append("{}: {:+.2f}% | approx USD {:,.0f}".format(x["pair"], x["change"], x["volume"]))
    else: lines.append("Market snapshot unavailable.")
    lines += ["", "NEWS & CATALYSTS — HEADLINES, NOT VERIFIED SIGNALS"]
    if chosen:
        for i, x in enumerate(chosen, 1):
            lines += [f'{i}. [{", ".join(x["tags"])}] {x["title"]}',
                      f'   {x["source"]} | {x["published"]} | {x["tone"]}',
                      f'   {x["link"]}']
    else: lines.append("No recent headlines retrieved from configured feeds.")
    if errors: lines += ["", "DATA SOURCE WARNINGS: " + "; ".join(errors)]
    lines += ["", "INTERPRETATION",
              "• Macro headlines may affect the whole market; coin tags indicate possible direct relevance.",
              "• Positive/negative wording is a keyword label, not a fact-check or prediction.",
              "• Open the source and verify the full story before acting.",
              "• News is context only: it does not create, confirm, or cancel a paper signal.",
              "• The technical scanner remains separate and rules-based."]
    state["sent_guids"] = list((old | {x["guid"] for x in chosen}))[-500:]
    state["last_briefing_date"] = now.date().isoformat()
    STATE.write_text(json.dumps(state, indent=2))
    return "\\n".join(lines)


def send_telegram(message):
    token, chat_id = os.getenv("TG_TOKEN", "").strip(), os.getenv("TG_CHAT_ID", "").strip()
    if not token or not chat_id:
        print(message)
        return
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    for start in range(0, len(message), 3900):
        body = urllib.parse.urlencode({"chat_id": chat_id, "text": message[start:start+3900]}).encode()
        req = urllib.request.Request(url, data=body)
        result = json.loads(urllib.request.urlopen(req, timeout=20).read().decode())
        if not result.get("ok"): raise RuntimeError("Telegram did not confirm briefing delivery")


if __name__ == "__main__":
    send_telegram(build_briefing())
