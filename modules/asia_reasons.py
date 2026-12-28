"""Articles that say why a stock moved, for the structured review of Asia.

Brokers' closing notes give the Korean and US reviews a reason for each stock. No such note reaches
us for Asia, and a headline rarely says why. These come closest:

  일본        株探 '話題株ピックアップ【夕刊】'   about 30 stocks a day, each with its close and the reason
  대만        鉅亨網 '〈焦點股〉' and the like       stories marked with the codes of the stocks
  중국·홍콩   the '异动' series                   headlines that name what moved and what moved it
  중화권      鉅亨網 '〈陸股盤後〉' and the like     closing notes

The model reads them as sources and writes a sentence of its own; nothing here is copied into a review.
"""

from __future__ import annotations

import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from html import unescape
from zoneinfo import ZoneInfo

import requests

from modules.asia_mover_news import BLOCKED_SOURCES, MACHINE_MADE, _search, _this_session
from modules.stock_headlines import repeats

KST = ZoneInfo("Asia/Seoul")
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
KABUTAN, PAUSE = "https://kabutan.jp/news/marketnews/", 3  # seconds between requests, as its robots.txt asks
PICK = re.compile(r"\s*[^<>]+?<\s*(\d{3}[\dA-Z])\s*>[^()]*\(\s*([+-]?[\d.]+)\s*[%％]\s*\)(.*?本日終値.*)", re.S)
STOCK = "https://api.stock.naver.com/stock/{}/basic"
LARGE = 5e11  # won; a smaller company is written about only when it is among the most traded
CNYES = "https://api.cnyes.com/media/api/v1/newslist/category/{}"
CLOSING = {"중국": ("cn_stock", "陸股盤後"), "홍콩": ("hk_stock", "港股盤後"), "대만": ("tw_stock", "台股盤後")}
TPEX = "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_quotes"
MOVES = {"중국": (("A股异动", "중국"), ("个股异动", "중국")), "홍콩": (("港股異動", "홍콩"), ("港股异动", "중국"))}
STORY, NOTE, TITLES = 350, 900, 50  # characters of a story and of a closing note; headlines per market
FOCUS = re.compile(r"焦點股|熱門股")  # the outlet's own mark for a story about a stock's move
LIST = 6  # a story marked with more stocks is a list of names, not a reason


def _get(url: str, **params) -> requests.Response:
    response = requests.get(url, params=params or None, headers=HEADERS, timeout=15)
    response.raise_for_status()
    return response


def _bare(html: str) -> str:
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", html))).strip()


def _opening(text: str, most: int) -> str:
    """The first whole sentences."""
    cut = text[:most]
    end = max(cut.rfind(mark) for mark in "。！？") + 1
    return cut if len(text) <= most or end < most // 3 else cut[:end]


def _story(tag: str, text: str, codes=(), quotes: dict | None = None, focus: bool = False) -> dict:
    """codes: the stocks it is about. quotes: {code: (name, change, line of business)} for those the review may not know.
    focus: worth looking a stock up for, even one that is not among the most traded."""
    return {"tag": tag, "text": text, "codes": list(codes), "quotes": quotes or {}, "focus": focus}


def closes(codes: dict[str, str], date: str, stated: dict[str, float] | None = None) -> dict[str, tuple[str, float, str]]:
    """{code: (Korean name, change, line of business)} at that day's close for the larger companies. codes: {code: code at the
    quote service}. stated: changes the article gives for the close; a different one is another day's."""
    def one(code: str) -> tuple[str, float, str] | None:
        try:
            row = _get(STOCK.format(codes[code])).json()
            name, change = str(row["stockName"]).strip(), float(row["fluctuationsRatio"])
            other_day = str(row["localTradedAt"])[:10] != date or stated and abs(change - stated[code]) >= 0.1
            return None if other_day or not name or float(row["marketValueKrwRaw"]) < LARGE else (name, change, str((row.get("industryCodeType") or {}).get("industryGroupKor") or ""))
        except (requests.RequestException, ValueError, KeyError, TypeError):
            return None

    with ThreadPoolExecutor(6) as pool:
        return {code: found for code, found in zip(codes, pool.map(one, codes)) if found}


def parse_picks(html: str) -> list[tuple[str, float, str]]:
    """[(code, change, text)] from one 株探 article."""
    body = html[html.find('<div class="body"') :].split("</article>")[0]
    found = (PICK.match(part) for part in _bare(body).split("■")[1:])
    return [(m[1], float(m[2]), _opening(m[3].split("本日終値", 1)[1].strip(), STORY)) for m in found if m]


def japan(date: str) -> list[dict]:
    listing = _get(KABUTAN, category=9).text
    pages = {
        page for page, title in re.findall(r'<a href="[^"]*[?;&]b=(n\d+)"[^>]*>(.*?)</a>', listing, re.S)
        if "話題株ピックアップ【夕刊】" in title and page[1:9] == date.replace("-", "")
    }
    picks = {}
    for page in sorted(pages):
        time.sleep(PAUSE)
        for code, change, text in parse_picks(_get(KABUTAN, b=page).text):
            picks.setdefault(code, (change, text))
    known = closes({code: f"{code}.T" for code in picks}, date, {code: change for code, (change, _) in picks.items()})
    return [_story("종목 기사 株探 마감 뒤", text, [code], {k: v for k, v in known.items() if k == code}) for code, (_, text) in picks.items()]


def cnyes(country: str, date: str) -> list[dict]:
    """The closing note, and for Taiwan every story marked with a stock listed there."""
    category, note = CLOSING[country]
    opens = datetime.strptime(date, "%Y-%m-%d").replace(hour=9, tzinfo=KST)
    until, rows = min(opens.replace(hour=18, minute=30), datetime.now(KST)), []
    for page in range(1, 6):
        found = _get(CNYES.format(category), startAt=int(opens.timestamp()), endAt=int(until.timestamp()), limit=30, page=page).json()["items"]
        rows += found["data"]
        if page >= int(found.get("last_page") or 1):
            break
    stories = []
    for row in rows:
        title, when = str(row["title"]).strip(), datetime.fromtimestamp(row["publishAt"], KST)
        if not opens <= when <= until:  # the feed answers in whole days
            continue
        at = f"{when:%H:%M}"
        body = _bare(unescape(row.get("content") or ""))
        codes = [code for code in row.get("stock") or [] if re.fullmatch(r"\d{4}", str(code))] if country == "대만" else []
        if note in title:
            stories.insert(0, _story(f"마감 정리 鉅亨網 {at}", f"{title} — {_opening(body, NOTE)}"))
        elif 0 < len(codes) <= LIST:
            stories.append(_story(f"종목 기사 鉅亨網 {at}", f"{title} — {_opening(body, STORY)}", codes, focus=bool(FOCUS.search(title))))
    return stories


def taiwan(date: str) -> list[dict]:
    stories = cnyes("대만", date)
    wanted = {code for story in stories if story["focus"] for code in story["codes"]}
    year, month, day = date.split("-")
    try:  # the second exchange; the first one's closes come with the review's own table
        for row in _get(TPEX).json():
            code, change = row["SecuritiesCompanyCode"], row["Change"].strip()
            if code in wanted and row["Date"] == f"{int(year) - 1911}{month}{day}" and re.fullmatch(r"[+-]?[\d.]+", change):
                quotes = {code: (row["CompanyName"], 100 * float(change) / (float(row["Close"]) - float(change)))}
                for story in stories:
                    story["quotes"].update(quotes if story["focus"] and code in story["codes"] else {})
    except (requests.RequestException, ValueError, KeyError, ZeroDivisionError) as exc:
        print(f"[이유 글] 대만 장외시장 시세 조회 실패: {type(exc).__name__}")
    return stories


def moves(country: str, date: str) -> list[dict]:
    """The 'what moved, and on what' headlines of the day."""
    kept, stories = [], []
    for query, edition in MOVES[country]:
        for article in _search(query, edition, date, "when:2d"):
            title = re.sub(r"(?:_[^_]{1,14})+$|財經新聞.*$|财经新闻.*$|\s*港美股资讯$", "", article["title"]).strip()
            if (
                not re.search("异动|異動", title) or ("港股" in title) is not (country == "홍콩") or "美股异动" in title
                or MACHINE_MADE.search(title) or BLOCKED_SOURCES.search(article["source"]) or not _this_session(article, country, date) or repeats(title, kept)
            ):
                continue
            kept.append(title)
            stories.append(_story(f"종목 기사 {article['source']} {article['published']:%H:%M}", title, re.findall(r"\((\d{5})\)", title)))
    stories = stories[:TITLES]
    known = closes({code: f"{code[1:]}.HK" for story in stories for code in story["codes"]}, date)  # only Hong Kong writes codes this way
    for story in stories:
        story["quotes"] = {code: known[code] for code in story["codes"] if code in known}
    return stories


SOURCES = {
    "일본": (japan,), "대만": (taiwan,),
    "중국": (lambda date: cnyes("중국", date), lambda date: moves("중국", date)),
    "홍콩": (lambda date: cnyes("홍콩", date), lambda date: moves("홍콩", date)),
}


def fetch(country: str, date: str) -> list[dict]:
    """The stories of that session (YYYY-MM-DD). What cannot be read is left out."""
    stories = []
    for read in SOURCES.get(country, ()):
        try:
            stories += read(date)
        except (requests.RequestException, ValueError, KeyError, TypeError, IndexError) as exc:
            print(f"[이유 글] {country} 조회 실패: {type(exc).__name__}: {exc}")
    print(f"[이유 글] {country} {len(stories)}건")
    return stories
