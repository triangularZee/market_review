"""Local-language headlines for Japan and Taiwan.

Google News RSS gives titles only. Bing News RSS (Japan) and the Taiwanese papers'
own RSS feeds also carry the opening sentences, which is where the reason usually is.

English wires rarely say why Tokyo or Taipei moved. Local papers put the reason
in the closing headline, so search them in Japanese and Traditional Chinese.
"""

from __future__ import annotations

import os
import re
import xml.etree.ElementTree as ET
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta, timezone
from email.utils import parsedate_to_datetime
from html import unescape
from urllib.parse import quote

import requests

LOCAL_TOPICS = {
    "일본": ("ja-JP", {
        "close": "日経平均 大引け OR 終値",
        "sectors": "東証 大引け 関連株 買い OR 売り",
        "macro": "日本株 日銀 OR 円相場 OR 長期金利",
        "movers": "ストップ高 OR 急騰 OR 急落 東証プライム 株価",
    }),
    "대만": ("zh-TW", {
        "close": "台股 收盤 加權指數",
        "flows": "台股 三大法人 外資 買超 OR 賣超",
        "tech": "台積電 聯發科 台股 收盤",
        "sectors": "台股 類股 領漲 OR 領跌 族群",
    }),
}

# Feeds with a summary: (outlet or None when the feed names it per item, url)
# Bing's feed says "personal, non-commercial use in an RSS aggregator" only. The owner
# chose to use it (2026-12-22); LOCAL_NEWS_BING=0 turns it off, which main.py does when
# sending the review to other people.
_BING = "https://www.bing.com/news/search?q={}&format=rss&setmkt={}&qft=sortbydate%3d%221%22"
SUMMARY_FEEDS = {
    "일본": [(None, _BING.format(quote(q), "ja-JP")) for q in ("日経平均 大引け", "東証大引け 日本株", "日本株 日銀 株価")],
    "대만": [
        (None, _BING.format(quote("台股 收盤 族群"), "zh-TW")),
        ("鉅亨網", "https://news.cnyes.com/rss/v1/news/category/tw_stock"),
        ("ETtoday", "https://feeds.feedburner.com/ettoday/finance"),
        ("Yahoo股市", "https://tw.stock.yahoo.com/rss?category=tw-market"),
        ("自由財經", "https://news.ltn.com.tw/rss/business.xml"),
        ("經濟日報", "https://money.udn.com/rssfeed/news/1001/5590?ch=money"),
        ("中央社", "https://feeds.feedburner.com/rsscna/finance"),
    ],
}
MARKET_TZ = {"일본": timezone(timedelta(hours=9)), "대만": timezone(timedelta(hours=8))}
SUMMARY_LEN = 220

# Newsrooms only: no broker blogs, stock forums or price pages.
LOCAL_SOURCES = {
    "일본": [
        "日本経済新聞", "日経電子版", "日経CNBC", "Reuters", "ロイター", "Bloomberg", "株探", "Kabutan", "読売新聞",
        "朝日新聞", "毎日新聞", "産経", "時事", "共同通信", "NHK", "東洋経済", "四季報オンライン",
        "ダイヤモンド", "みんかぶ", "トレーダーズ", "日刊工業新聞", "QUICK",
    ],
    "대만": [
        "中央社", "經濟日報", "UDN", "聯合新聞網", "工商時報", "鉅亨網", "自由財經", "自由時報", "中時新聞網",
        "MoneyDJ", "ETtoday", "台視新聞", "非凡新聞", "三立新聞", "TVBS", "風傳媒", "財訊", "今周刊",
        "DIGITIMES", "科技新報", "Yahoo股市", "民視", "公視", "旺得富",
    ],
}

# Pages that are not about today's close: previews, intraday notes, rankings, forums.
LOW_SIGNAL = re.compile(
    r"前場|前引け|午前の終値|公算|寄り付き|見通し|予想|ランキング|本日の|本日注目|市場変更|今日の株|明日|来週|PTS|夜間|始値|注目銘柄|決算発表予定"
    r"|盤中|盤前|開盤|早盤|明日|明天|下週|注意股|處置股|同學會|排行|日榜|ETF|展望|預測|目標價|投資日誌|《美股》|美股"
    r"|上週|上周|本週|本周|今年|年度|累計|一次看|這檔|這\d檔|心法|教主|達人|老師"
)
# The local papers also cover neighbouring markets in the same words.
OTHER_MARKET = re.compile(r"上海株|香港株|中国株|韓国株|米国株|シカゴ|先物 大取|港股|陸股|恒指|A股|韓股|日股|日經")
INDEX_WORD = re.compile(r"日経平均|東証大引け|東京株式|台股|大盤|加權")
FLOW = re.compile(r"三大法人|外資|投信")
AMOUNT = re.compile(r"(\d[\d,]*)(?:\.\d+)?億")
SITE_TAIL = re.compile(r"\s*(?:\||-)\s*[^|\-]{1,8}$")
CLOSE = re.compile(r"大引け|終値|收盤|終場|收漲|收跌|收\s?[\d,]{5,}")
REASON = re.compile(
    r"買い|売り|買わ|売ら|関連|主導|けん引|牽引|受け|期待|懸念|警戒|好感|嫌気|利上げ|円安|円高ドル安|物色"
    r"|領漲|領跌|帶動|激勵|受惠|題材|族群|類股|資安|外資|法人|買超|賣超|利多|利空|權值"
)
UP = re.compile(r"続伸|反発|上昇|急伸|大幅高|最高値|\d円高|\d銭高|大漲|收漲|上漲|漲逾|漲點|噴\s?\d|連\s?\d\s?[漲紅]|反攻|反彈|收紅|創高")
DOWN = re.compile(r"続落|反落|下落|急落|大幅安|\d円安の|\d銭安|大跌|收跌|下跌|重挫|跌逾|連\s?\d\s?[跌黑]|收黑|殺低")
MAX_ITEMS = 8


def headline_direction(title: str) -> int:
    up, down = bool(UP.search(title)), bool(DOWN.search(title))
    return 0 if up == down else (1 if up else -1)


def _source_rank(source: str, country: str) -> int | None:
    folded = source.casefold()
    return next((i for i, name in enumerate(LOCAL_SOURCES[country]) if name.casefold() in folded), None)


def _clean_title(title: str, source: str) -> str:
    if source:
        title = re.sub(rf"\s+-\s+{re.escape(source)}\s*$", "", title)
    while SITE_TAIL.search(title) and "|" in title:
        title = SITE_TAIL.sub("", title)  # '... | 證券', '... | 下班經濟學 | 財經'
    return re.sub(r"\s*[-|]\s*證券$", "", title).strip()


def _amounts(title: str) -> set[str]:
    return {value.replace(",", "") for value in AMOUNT.findall(title)}


def _tokens(title: str) -> set[str]:
    """Character bigrams, digits normalised (full-width digits, commas)."""
    text = title.translate(str.maketrans("０１２３４５６７８９", "0123456789"))
    text = re.sub(r"[\W_]+", "", text)
    return {text[i : i + 2] for i in range(len(text) - 1)}


def _is_repeat(title: str, chosen: list[str]) -> bool:
    tokens = _tokens(title)
    return any(
        len(tokens & other) >= 0.5 * max(min(len(tokens), len(other)), 1)
        for other in map(_tokens, chosen)
    )


def select_local_news(
    topics: dict[str, list[dict]],
    country: str,
    market_date: str,
    direction: int = 0,
    limit: int = MAX_ITEMS,
) -> list[dict]:
    """Same-day newsroom headlines, reasons first, near-duplicates and one-outlet pile-ups removed."""
    if not market_date:
        return []
    same_day = [
        a for articles in topics.values() for a in articles if a.get("published_date") == market_date
    ]
    # How many different same-day headlines quote each flow amount (all outlets, not just ours).
    quoted = Counter(
        amount
        for title in {str(a.get("title", "")) for a in same_day}
        if FLOW.search(title)
        for amount in _amounts(title)
    )
    ranked = []
    for article in same_day:
        source = str(article.get("source", "")).strip()
        title = _clean_title(str(article.get("title", "")).strip(), source)
        rank = _source_rank(source, country)
        if rank is None or not title or LOW_SIGNAL.search(title) or OTHER_MARKET.search(title):
            continue
        amounts = _amounts(title)
        if FLOW.search(title) and amounts and max(quoted[a] for a in amounts) < 2 <= max(quoted.values()):
            continue  # an amount nobody else reports is usually another day's or another board's
        found = headline_direction(title)
        if direction and found and found != direction and (CLOSE.search(title) or INDEX_WORD.search(title)):
            continue  # an index headline that contradicts the close is about another day or board
        reasons = len(set(REASON.findall(title)))
        summary = str(article.get("summary", ""))
        about_market = bool(INDEX_WORD.search(title) or CLOSE.search(title) or FLOW.search(title))
        score = (
            2 * min(reasons, 3) + (2 if CLOSE.search(title) else 0) - rank * 0.05
            + (5 if summary and about_market else 0)
        )
        ranked.append((score, LOCAL_SOURCES[country][rank], {**article, "title": title, "source": source}))

    ranked.sort(key=lambda item: item[0], reverse=True)
    chosen, per_source = [], {}
    for _, outlet, article in ranked:
        if len(chosen) >= limit:
            break
        if per_source.get(outlet, 0) >= 2 or _is_repeat(article["title"], [c["title"] for c in chosen]):
            continue
        per_source[outlet] = per_source.get(outlet, 0) + 1
        chosen.append(article)
    return chosen


def _plain(text: str | None) -> str:
    text = re.sub(r"<[^>]+>", " ", unescape(unescape(text or "")))
    text = re.sub(r"《詳全文\.*》|內文連結", "", text)
    return re.sub(r"\s+", " ", text).strip()


def _cut(text: str, limit: int = SUMMARY_LEN) -> str:
    """End on a full sentence when there is one."""
    if len(text) <= limit:
        return text
    end = max(text.rfind(mark, 0, limit) for mark in "。；")
    return text[: end + 1] if end > limit // 3 else text[:limit] + "…"


def parse_feed(content: bytes, outlet: str | None, country: str) -> list[dict]:
    articles = []
    for item in ET.fromstring(content).iter("item"):
        fields = {child.tag.rsplit("}", 1)[-1]: child.text for child in item}
        title = _plain(fields.get("title"))
        try:
            published = parsedate_to_datetime(re.sub(r"\s+", " ", fields.get("pubDate") or "").strip())
        except (TypeError, ValueError):
            continue
        if published.tzinfo is not None:
            published = published.astimezone(MARKET_TZ[country])
        if title:
            articles.append({
                "title": re.sub(r"^【市況】", "", title),
                "source": outlet or _plain(fields.get("Source")),
                "published_date": published.date().isoformat(),
                "summary": _cut(_plain(fields.get("description"))),
            })
    return articles


def fetch_summary_feeds(country: str) -> list[dict]:
    """Each feed is optional: one that is down or blocked just contributes nothing."""

    def load(feed: tuple[str | None, str]) -> list[dict]:
        outlet, url = feed
        try:
            response = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=10)
            response.raise_for_status()
            return parse_feed(response.content, outlet, country)
        except (requests.RequestException, ET.ParseError) as exc:
            print(f"  [현지 RSS] {outlet or 'Bing'} 실패: {type(exc).__name__}")
            return []

    feeds = [
        feed for feed in SUMMARY_FEEDS[country]
        if "bing.com" not in feed[1] or os.environ.get("LOCAL_NEWS_BING", "1") != "0"
    ]
    with ThreadPoolExecutor(3) as pool:
        return [article for articles in pool.map(load, feeds) for article in articles]


def fetch_local_news(report_date: str | None = None) -> dict[str, dict[str, list[dict]]]:
    from news_scraper import fetch_all_topic_news

    return {
        country: {
            "summaries": fetch_summary_feeds(country),
            **fetch_all_topic_news(topics, report_date, locale=locale, num=60),
        }
        for country, (locale, topics) in LOCAL_TOPICS.items()
    }
