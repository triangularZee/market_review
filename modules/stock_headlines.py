"""Headlines about the US and Korean stocks that moved, one search per stock.

Without them the reasons for single US stocks come from one Telegram channel (12/22-24: that note
covered 29 of 36 moves of 1% or more, headlines 25, either one 35). A headline is kept by its
time, outlet and whether it names the company; whether it gives a reason is for the model.
Japan, Taiwan, China and Hong Kong have their own search (asia_mover_news).
"""

from __future__ import annotations

import re
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from html import unescape
from urllib.parse import quote
from zoneinfo import ZoneInfo

import requests

from modules.asia_local_news import _tokens

KST, NEW_YORK = ZoneInfo("Asia/Seoul"), ZoneInfo("America/New_York")
HEADERS = {"User-Agent": "Mozilla/5.0"}
PER_STOCK = 5  # more headlines rather than a list of words that would sort them
# Pages written by machines from price or filing data, not by a newsroom.
MACHINE_MADE = re.compile(
    r"재경일보|TOKENPOST|MarketBeat|Defense World|ETF Daily|Simply Wall|Zacks|AD HOC|Stocktwits|Trading ?View|Moomoo|Quiver|GuruFocus"
    r"|Insider Monkey|stocktitan|openPR|Kalkine|timothysykes|StocksToTrade|Meyka|Ainvest|BigGo", re.I
)
FORM = {"inc", "corp", "corporation", "co", "company", "ltd", "limited", "plc", "nv", "sa", "holdings", "holding", "group", "adr", "class", "the", "and", "&"}


def spellings(english: str, code: str) -> list[str]:
    """'Micron Technology Inc', 'MU' -> ['Micron Technology', 'Micron', 'MU']; a Korean name stays as it is."""
    if re.search(r"[가-힣]", english) or not english.isascii():
        return [english]
    words = []
    for word in re.sub(r"[.,()]", " ", english).split():
        if word.lower() in FORM:
            if words:
                break
            continue
        words.append(word)
    names = [" ".join(words[:2])] if words else []
    if len(words) > 1 and len(words[0]) >= 5:
        names.append(words[0])
    code = re.sub(r"[ .].*", "", code)
    return names + ([code] if len(code) >= 2 else [])


def repeats(title: str, kept: list[str], share: float = 0.8) -> bool:
    """The same headline again. Two that merely name the same stocks are not: at one half, the title
    with the reason for 삼성전자·SK하이닉스 was dropped beside one that only gave the fall (12/28)."""
    mine = _tokens(title)
    return any(len(mine & other) >= share * max(min(len(mine), len(other)), 1) for other in map(_tokens, kept))


def names_it(title: str, names: list[str]) -> bool:
    """A word that starts with the name ('Space' finds 'SpaceX'); a ticker only as it is written."""
    return any(
        re.search(rf"\b{re.escape(n)}\b", title) if n.isupper() else re.search(rf"\b{re.escape(n)}", title, re.I) for n in names
    )


def queries(names: list[str], day: datetime, country: str) -> list[str]:
    """A date range finds a fraction of what 'the last day' finds (12/28: KH바텍 0 of 7 headlines),
    so a review of today or yesterday asks for the last day or two."""
    if country == "한국":
        days = (datetime.now(KST).date() - day.date()).days + 1
        if days <= 2:
            return [f'"{names[0]}" 특징주 when:{days}d', f'"{names[0]}" when:{days}d']
        return [f'"{names[0]}" (주가 OR 특징주) after:{day:%Y-%m-%d} before:{day + timedelta(days=2):%Y-%m-%d}']
    terms = " OR ".join(f'"{n}"' if not n.isupper() else f'"{n} stock"' for n in names)
    return [f"({terms}) (stock OR shares) after:{day:%Y-%m-%d} before:{day + timedelta(days=2):%Y-%m-%d}"]


def _search(query: str, country: str) -> list[ET.Element]:
    locale = "hl=ko&gl=KR&ceid=KR:ko" if country == "한국" else "hl=en-US&gl=US&ceid=US:en"
    url = f"https://news.google.com/rss/search?q={quote(query)}&{locale}"
    for wait in (2, 0):
        try:
            response = requests.get(url, headers=HEADERS, timeout=10)
            response.raise_for_status()
            return list(ET.fromstring(response.content).iter("item"))
        except (requests.RequestException, ET.ParseError):
            time.sleep(wait)
    return []


def fetch(movers: dict[str, dict], date: str, country: str = "미국") -> dict[str, list[dict]]:
    """{name: [{title, source, at}]} for the largest moves; {} when searching fails."""
    day = datetime.strptime(date, "%Y-%m-%d")
    opened, until = day.replace(hour=4, tzinfo=NEW_YORK), (day + timedelta(days=1)).replace(hour=7, minute=20, tzinfo=KST)
    if country == "한국":
        opened, until = day.replace(hour=7, tzinfo=KST), day.replace(hour=20, tzinfo=KST)
    chosen = sorted(movers.items(), key=lambda item: -abs(item[1]["change"]))

    def one(item):
        name, mover = item
        names, kept = spellings(mover["english"], mover["code"]), []
        for entry in (e for query in queries(names, day, country) for e in _search(query, country)) if names else ():
            outlet = (entry.findtext("source") or "").strip()
            title = re.sub(r"\s+", " ", unescape(entry.findtext("title") or "")).strip().removesuffix(f" - {outlet}").strip()
            try:
                at = parsedate_to_datetime(entry.findtext("pubDate") or "")
            except (TypeError, ValueError):
                continue
            if not opened <= at <= until or MACHINE_MADE.search(outlet) or not names_it(title, names):
                continue
            if not repeats(title, [k["title"] for k in kept]):
                kept.append({"title": title, "source": outlet, "at": f"{at.astimezone(KST):%H:%M}"})
            if len(kept) >= PER_STOCK:
                break
        return name, kept

    try:
        with ThreadPoolExecutor(8) as pool:
            found = {name: kept for name, kept in pool.map(one, chosen) if kept}
    except Exception as exc:  # noqa: BLE001  a bonus: the review goes out without it
        print(f"[종목 기사] 건너뜀: {type(exc).__name__}: {exc}")
        return {}
    print(f"[종목 기사] {country} {len(found)}/{len(chosen)}종목 · 제목 {sum(map(len, found.values()))}건")
    return found
