"""Two blocks about industries, both asked for on 2027-01-02, when the review had the day's sectors only.

'업종 흐름', for every market: the industries and the large stocks that closed at a 52-week high, and the
industries that gained and lost most over the last month.

  industries  미국  the industry and theme ETFs of etf_flow
              한국  Naver's industries, put together here from the closes of their stocks
              중국 Shenwan (Tencent) · 홍콩 Hang Seng Composite (Eastmoney) · 일본 TOPIX (the exchange) ·
              대만 the exchange's (Cnyes): the indices of '상승/하락 섹터', with a year of closes
  stocks      the largest by market value, grouped by industry, with a year of closes: abroad from Yahoo, in
              Korea the exchange's own, which another program leaves in KOREA_CLOSES_DIR each afternoon
              (Yahoo stands in when they are not there)

'여러 시장 공통 업종', twice a day: the industries at a 52-week high, or low, in several markets at once. An
industry counts in a market when a tenth of its value is at a high. Mainland China and Hong Kong are one
region, and foreign receipts in New York are left out: one company in two places is not two markets.

A high is a close above every other one of the last 52 weeks; the same price again is not a new high.
A month is counted from the same day of the month before.
All of it is prices, so code writes the lines. The model is not shown them: a month's gain among the
day's changes would invite it to call it today's. What cannot be read leaves its own line out.
"""

from __future__ import annotations

import calendar
import csv
import json
import os
import re
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date as Date, datetime, timedelta, timezone
from pathlib import Path

import requests

from modules.asia_sectors import HANG_SENG, SHENWAN
from modules.etf_flow import NO_STOCKS
from modules.industries import ABROAD, BY_STOCK, KOREAN, SHARED

HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
LOGS = Path(__file__).resolve().parents[1] / "logs"
KOREA_KEPT, TAIWAN_KEPT = LOGS / "korea_industries.json", LOGS / "taiwan_largest.json"
HISTORY_KEPT = {"중국": LOGS / "sectors_cn.json", "홍콩": LOGS / "sectors_hk.json", "일본": LOGS / "sectors_jp.json", "대만": LOGS / "sectors_tw.json"}
YAHOO = ("https://query1.finance.yahoo.com/v7/finance/spark", "https://query2.finance.yahoo.com/v7/finance/spark")
LARGEST = "https://api.stock.naver.com/stock/exchange/{}/marketValue"
INDUSTRIES = "https://m.stock.naver.com/api/stocks/industry"

HEADING = "업종 흐름 (52주 신고가는 종가 기준)"
HEADING_US = "업종 흐름 (업종 ETF, 52주 신고가는 종가 기준)"
HEADING_SHARED = "여러 시장 공통 업종 (52주, 종가 기준)"
LISTED = 120  # closes a stock or an index needs before its high means anything
SHOWN = 4  # industries on each side, as in '상승/하락 섹터'
HIGHS, NAMES, IN_ONE = 6, 10, 2  # industries at a high; stocks at a high that are named, and of one industry
ENOUGH = 0.9  # share of the stocks or indices that must have been read
SECONDS = 90  # the review does not wait longer for this, counted from the start; it is read beside the rest
FRESH_DAYS = 7
SMALLEST, MEMBERS, TOGETHER = 3e11, 3, 2e12  # Korea: won a stock must be worth; an industry needs so many stocks, worth so much
LIMIT = 0.31  # Korea: no stock can move more in a day
# The largest fall and rise of one session that can be real. Beyond them the closes do not know of a split.
STEPS = {"한국": (0.69, 1.31), "중국": (0.78, 1.22), "일본": (0.68, 1.45), "대만": (0.80, 1.22), "홍콩": (0.55, 1.90), "미국": (0.55, 1.90)}
APART = 5.0  # %p between the day's change in the exchange's list and in the closes that means the same; a dividend takes less
US_KINDS = {"기술", "소비", "금융", "헬스케어", "산업", "전력", "에너지", "금속"}
PER_KIND = 2

COUNTRIES = ("한국", "일본", "대만", "미국", "중국", "홍콩")
REGION = {"중국": "중국·홍콩", "홍콩": "중국·홍콩"}
PART, AT_LEAST = 0.10, 3  # of an industry's value that is at a high; or of its stocks, when they are so many
REGIONS, TOP, OTHERS = 2, 3, 5  # regions that make it shared; industries with a line of their own; names of the rest
STALE = 4  # days since a market's last session, after which it has been closed too long to compare

PAGES = {  # exchange: pages of 100
    "미국": {"NYSE": 3, "NASDAQ": 2}, "중국": {"SHANGHAI": 2, "SHENZHEN": 2}, "홍콩": {"HONG_KONG": 2}, "일본": {"TOKYO": 3},
}
SUFFIX = {"SHANGHAI": ".SS", "SHENZHEN": ".SZ", "HONG_KONG": ".HK", "TOKYO": ".T"}
TAIWAN_LARGEST = 150
TOPIX_CODES = {  # the exchange's chart numbers
    "수산·농림": 321, "광업": 322, "건설": 323, "식품": 324, "섬유": 325, "제지": 326, "화학": 327, "제약": 328, "석유·석탄": 329, "고무": 330, "유리·토석": 331,
    "철강": 332, "비철금속": 333, "금속제품": 334, "기계": 335, "전기기기": 336, "자동차·운송장비": 337, "정밀기기": 338, "기타 제품": 339, "전력·가스": 340,
    "육상운송": 341, "해운": 342, "항공": 343, "창고·물류": 344, "정보통신": 345, "종합상사·도매": 346, "소매": 347, "은행": 348, "증권": 349, "보험": 350,
    "기타 금융": 351, "부동산": 352, "서비스": 353,
}
TAIWAN_CODES = {  # Cnyes numbers; the exchange's four newest indices have none
    "화학": 4, "바이오·의료": 5, "시멘트": 15, "식품": 16, "플라스틱": 17, "섬유": 18, "전기기계": 19, "전선": 20, "유리·세라믹": 22, "제지": 23, "철강": 24, "고무": 25,
    "자동차": 26, "건설": 28, "해운·항공": 29, "관광": 30, "금융보험": 31, "유통": 32, "전력·가스": 35, "반도체": 36, "컴퓨터·주변기기": 37, "광전": 38,
    "통신네트워크": 39, "전자부품": 40, "전자유통": 41, "정보서비스": 42, "기타전자": 43,
}
Closes = list[tuple[str, float]]  # (day, close), oldest first


@dataclass
class Stock:
    symbol: str  # Yahoo's
    name: str
    industry: str
    worth: float  # market value in the market's own money
    change: float | None = None  # %, from the exchange's list
    traded: str = ""  # the day of that change
    shares: float = 0  # when the list is not today's: worth is then counted from the day's close
    closes: Closes = field(default_factory=list)


@dataclass
class Industry:
    name: str
    month: float | None  # %
    high: bool
    kind: str = ""  # United States: at most two funds of a kind in one line


# ── what a year of closes says
def month_before(day: str) -> str:
    """2026-12-30 -> 2026-11-30, 2027-03-31 -> 2027-02-28."""
    at = Date.fromisoformat(day)
    year, month = (at.year, at.month - 1) if at.month > 1 else (at.year - 1, 12)
    return Date(year, month, min(at.day, calendar.monthrange(year, month)[1])).isoformat()


def gain(closes: Closes, day: str) -> float | None:
    """% since the last close on or before the same day of the month before."""
    start = [close for at, close in closes if at <= month_before(day)]
    return (closes[-1][1] / start[-1] - 1) * 100 if start and closes[-1][0] == day else None


def _year(closes: Closes, day: str) -> list[float]:
    """The closes of the last 52 weeks; [] for what did not trade that day or has not been listed long."""
    since = (Date.fromisoformat(day) - timedelta(weeks=52)).isoformat()
    year = [close for at, close in closes if since < at <= day]
    return year if len(year) >= LISTED and closes[-1][0] == day else []


def at_high(closes: Closes, day: str) -> bool:
    year = _year(closes, day)
    return bool(year) and year[-1] > max(year[:-1])


def at_low(closes: Closes, day: str) -> bool:
    year = _year(closes, day)
    return bool(year) and year[-1] < min(year[:-1])


def _industry(name: str, closes: Closes, day: str) -> Industry:
    return Industry(name, gain(closes, day), at_high(closes, day))


# ── stocks
def _get(url: str, **params):
    response = requests.get(url, params=params or None, headers=HEADERS, timeout=10)
    response.raise_for_status()
    return response


def read_chart(chart: dict) -> Closes:
    """Yahoo's closes by local day. The day's own bar can be missing, or miss the closing auction (Hong
    Kong 12/31: 10.70, closed at 10.74), so the last price beside it is used."""
    meta, closes = chart["meta"], {}
    zone = timezone(timedelta(seconds=meta.get("gmtoffset") or 0))
    for stamp, close in zip(chart.get("timestamp") or [], chart["indicators"]["quote"][0].get("close") or []):
        if close:
            closes[datetime.fromtimestamp(stamp, zone).date().isoformat()] = close
    if meta.get("regularMarketPrice") and meta.get("regularMarketTime"):
        last = datetime.fromtimestamp(meta["regularMarketTime"], zone).date().isoformat()
        if last >= max(closes, default=""):
            closes[last] = meta["regularMarketPrice"]
    return sorted(closes.items())


def add_closes(stocks: list[Stock], day: str) -> list[Stock]:
    """The stocks Yahoo knows, with a year of closes up to that day."""
    def read(group: list[Stock]) -> dict[str, Closes]:
        for url in YAHOO:
            try:
                rows = _get(url, symbols=",".join(s.symbol for s in group), range="1y", interval="1d").json()["spark"]["result"]
                return {row["symbol"]: read_chart(row["response"][0]) for row in rows or []}
            except (requests.RequestException, ValueError, KeyError, IndexError, TypeError):
                continue
        return {}

    groups = [stocks[i : i + 20] for i in range(0, len(stocks), 20)]  # as many as Yahoo takes at once
    with ThreadPoolExecutor(4) as pool:
        found = {symbol: closes for part in pool.map(read, groups) for symbol, closes in part.items()}
    for stock in stocks:
        stock.closes = [x for x in found.get(stock.symbol) or [] if x[0] <= day]
        if stock.shares and stock.closes:
            stock.worth = stock.shares * stock.closes[-1][1]
    return [s for s in stocks if s.closes]


def sound(stocks: list[Stock], country: str) -> list[Stock]:
    """Without those whose closes cannot be compared over the year: a split that Yahoo does not know of looks
    like a high or a low. At the end of 2026 those were 8 of 2,182 stocks. STX went from 3,530 to 410,465
    while it was not even trading."""
    held = Counter(day for s in stocks for day, _ in s.closes)
    place = {day: i for i, day in enumerate(sorted(day for day, count in held.items() if 2 * count >= len(stocks)))}
    low, high = STEPS[country]

    def steady(stock: Stock) -> bool:
        closes = stock.closes
        if stock.change is not None and stock.traded == closes[-1][0] and len(closes) > 1 and abs((closes[-1][1] / closes[-2][1] - 1) * 100 - stock.change) > APART:
            return False
        for (before, a), (after, b) in zip(closes, closes[1:]):
            sessions = max(1, place.get(after, 0) - place.get(before, 0))  # a missing close makes two days one step
            if not low**sessions <= b / a <= high**sessions:
                return False
        return True

    return [s for s in stocks if steady(s)]


def _symbol(exchange: str, code: str) -> str | None:
    """Yahoo's symbol. In Hong Kong a stock has a second code for trading in yuan (80700), and a few
    American ones have a code nobody trades (04338)."""
    if exchange == "HONG_KONG":
        number = int(code) if code.isdigit() else 0
        return None if not number or number >= 80000 or 4330 <= number < 4340 else f"{number:04d}.HK"
    return code + SUFFIX[exchange] if exchange in SUFFIX else re.sub(r"[./ ]", "-", code)


def largest(country: str) -> list[Stock]:
    def read(page: tuple[str, int]) -> list[dict]:
        return _get(LARGEST.format(page[0]), page=page[1], pageSize=100).json().get("stocks") or []

    pages, stocks, seen = [(exchange, n + 1) for exchange, count in PAGES[country].items() for n in range(count)], [], set()
    with ThreadPoolExecutor(5) as pool:
        for (exchange, _), rows in zip(pages, pool.map(read, pages)):
            for row in rows:
                symbol, group = _symbol(exchange, str(row.get("symbolCode") or "")), row.get("industryCodeType") or {}
                name = re.sub(r"\s+Co\.?,?\s+Ltd\.?(?=\s+Class|$)", "", str(row.get("stockName") or "").strip())
                name = re.sub(r" Class [A-C]$", "", name) if country == "미국" else name
                if row.get("stockEndType") == "stock" and symbol and name and "우선주" not in name and name not in seen:  # 알파벳 is two shares of one company
                    seen.add(name)
                    industry = BY_STOCK.get(symbol) or ABROAD.get(str(group.get("code"))) or str(group.get("industryGroupKor") or "기타")
                    change, traded = row.get("fluctuationsRatioRaw"), str(row.get("localTradedAt") or "")[:10]
                    stocks.append(Stock(symbol, name, industry, float(row.get("marketValueRaw") or 0), None if change is None else float(change), traded))
    return stocks


def _korean_symbol(code: str, market: str) -> str:
    return code + (".KS" if market == "KOSPI" else ".KQ")


def korean_official(day: str) -> list[Stock]:
    """Every company worth 3,000억원 with a year of the exchange's own closes, splits counted in, from the two
    tables another program writes each afternoon; [] when they are not there or are too old."""
    folder = os.environ.get("KOREA_CLOSES_DIR")
    if not folder:
        return []
    try:
        with open(Path(folder) / "universe.csv", encoding="utf-8", newline="") as file:
            listed = {row["code"]: row for row in csv.DictReader(file)}
        with open(Path(folder) / "closes.csv", encoding="utf-8", newline="") as file:
            head, *rows = [row for row in csv.reader(file) if row]
    except (OSError, ValueError, KeyError) as exc:
        print(f"[업종 흐름] 한국 공식 종가를 읽지 못함: {type(exc).__name__}")
        return []
    rows = [row for row in rows if row[0][:10] <= day]
    if not rows or (Date.fromisoformat(day) - Date.fromisoformat(rows[-1][0][:10])).days > STALE:
        print(f"[업종 흐름] 한국 공식 종가가 {rows[-1][0][:10] if rows else '없음'}까지라 쓰지 않음")
        return []
    stocks = []
    for place, code in enumerate(head[1:], 1):
        about, closes = listed.get(code), [(row[0][:10], float(row[place])) for row in rows if row[place]]
        if about and closes:
            symbol = _korean_symbol(code, about["market"])
            industry = BY_STOCK.get(symbol) or KOREAN.get(about["industry"], about["industry"])
            stocks.append(Stock(symbol, about["name"], industry, float(about["shares"]) * closes[-1][1], closes=closes))
    return stocks


def korean() -> list[Stock]:
    """The same companies from Naver, for Yahoo's closes. Read once a week: it takes about a hundred pages.
    Preferred shares and shell companies are left out."""
    try:
        kept = json.loads(KOREA_KEPT.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        kept = {}
    if kept and (Date.today() - Date.fromisoformat(kept["read"])).days < FRESH_DAYS:
        return [Stock(*row[:4], shares=row[4]) for row in kept["rows"]]

    def read(group: dict) -> list[list]:
        rows, page = [], 1
        while True:
            found = _get(f"{INDUSTRIES}/{group['no']}", page=page, pageSize=100).json()
            for row in found.get("stocks") or []:
                market, worth, price = (row.get("stockExchangeType") or {}).get("name"), float(row.get("marketValueRaw") or 0), float(row.get("closePriceRaw") or 0)
                if (row.get("stockEndType") == "stock" and market in {"KOSPI", "KOSDAQ"} and str(row["itemCode"]).endswith("0")
                        and "스팩" not in row["stockName"] and worth >= SMALLEST and price):
                    symbol = _korean_symbol(row["itemCode"], market)
                    rows.append([symbol, row["stockName"], BY_STOCK.get(symbol) or KOREAN.get(group["name"], group["name"]), worth, worth / price])
            if page * 100 >= int(found.get("totalCount") or 0):
                return rows
            page += 1

    try:
        groups = [g for g in _get(INDUSTRIES, page=1, pageSize=100).json()["groups"] if g["name"] != "기타"]
        with ThreadPoolExecutor(6) as pool:
            rows = [row for part in pool.map(read, groups) for row in part]
        rows = list({row[0]: row for row in rows}.values())
        if len(rows) < 300:
            raise ValueError(f"{len(rows)}개")
        _keep(KOREA_KEPT, {"read": Date.today().isoformat(), "rows": rows})
    except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
        print(f"[업종 흐름] 한국 업종 목록 조회 실패: {type(exc).__name__} {exc}, 지난 목록 {len(kept.get('rows') or [])}개를 씀")
        rows = kept.get("rows") or []
    return [Stock(*row[:4], shares=row[4]) for row in rows]


def taiwanese(listed: dict, shares: dict[str, float], industry_of, day: str = "") -> list[Stock]:
    """The largest of the exchange's own table of that day: {code: (name, close, change)}. Receipts of
    foreign shares (91...) are left out: the count beside them is that of the company's own shares."""
    found = []
    for code, (name, close, moved) in listed.items():
        try:
            price, step = (float(str(x).replace(",", "")) for x in (close, moved))
            if not code.startswith("91"):
                industry = BY_STOCK.get(f"{code}.TW") or industry_of(name) or "기타"
                found.append(Stock(f"{code}.TW", name, industry, price * shares[code], 100 * step / (price - step), day, shares[code]))
        except (KeyError, ValueError, ZeroDivisionError):
            continue
    return sorted(found, key=lambda s: -s.worth)[:TAIWAN_LARGEST]


def taiwanese_kept() -> list[Stock]:
    """The list of the last Taiwan review, for the runs that do not read the exchange's table."""
    try:
        return [Stock(symbol, name, industry, 0.0, shares=shares) for symbol, name, industry, shares in json.loads(TAIWAN_KEPT.read_text(encoding="utf-8"))]
    except (OSError, ValueError, TypeError):
        return []


_markets: dict[tuple[str, str], tuple[list[Stock], int]] = {}
_reading = {country: threading.Lock() for country in COUNTRIES}


def market(country: str, day: str, listed=None, display=None) -> tuple[list[Stock], int]:
    """(the large stocks of a market with a year of closes up to that day, how many there should be). Read
    once in a run: the review of a market and the comparison of all of them use the same.
    listed: () -> the stocks of Taiwan. display: a stock's name as the rest of the review writes it."""
    with _reading[country]:
        if (country, day) in _markets:
            return _markets[country, day]
        stocks = korean_official(day) if country == "한국" else []
        asked = len(stocks)
        if not stocks:
            wanted = korean() if country == "한국" else (listed or taiwanese_kept)() if country == "대만" else largest(country)
            asked, stocks = len(wanted), sound(add_closes(wanted, day), country)
            if country == "한국":
                print(f"[업종 흐름] 한국은 야후 종가 {len(stocks)}/{asked}개로 대신함")
        for stock in stocks:  # CCB(중국건설은행) stands inside brackets here
            stock.name = re.sub(r"(?<=.)\([^()]*\)", "", display(stock.name) if display else stock.name).strip()
        if country == "대만" and listed and stocks and len(stocks) >= ENOUGH * asked:
            _keep(TAIWAN_KEPT, [[s.symbol, s.name, s.industry, s.shares] for s in stocks])
        _markets[country, day] = stocks, asked
        return stocks, asked


# ── industries
def together(stocks: list[Stock]) -> Closes:
    """One index of these stocks: each day's gain, weighted by what each was worth the day before. A day
    Yahoo has no close for keeps the last one (LG에너지솔루션 on 12/29: without it its industry rose 9.9%)."""
    days = sorted({day for stock in stocks for day, _ in stock.closes})
    level, index, last = 100.0, [], {}
    prices = [(dict(s.closes), s.worth / s.closes[-1][1], s.symbol) for s in stocks]
    for day in days:
        before = after = 0.0
        for closes, count, symbol in prices:
            known, now = last.get(symbol), closes.get(day, last.get(symbol))
            if known and abs(now / known - 1) <= LIMIT:
                before += count * known
                after += count * now
            last[symbol] = now
        level *= after / before if before else 1
        index.append((day, level))
    return index


def korean_industries(stocks: list[Stock], day: str) -> list[Industry]:
    """A company listed in the last months is not in its industry yet: its first weeks would be the industry's."""
    members = {}
    for stock in stocks:
        if len(stock.closes) >= LISTED:
            members.setdefault(stock.industry, []).append(stock)
    return [
        _industry(name, together(part), day) for name, part in members.items()
        if len(part) >= MEMBERS and sum(s.worth for s in part) >= TOGETHER
    ]


def american_industries(funds: list, day: str) -> list[Industry]:
    """Highs by price, the month with distributions counted back in: most funds pay out in December."""
    return [
        Industry(fund.name, gain(fund.adjusted, day) if fund.adjusted else None, bool(fund.closes) and at_high(fund.closes, day), fund.kind)
        for fund in funds if fund.kind in US_KINDS and fund.code not in NO_STOCKS
    ]


def _tencent(code: str) -> Closes:
    rows = _get("https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get", param=f"pt01{code},day,,,270,").json()["data"][f"pt01{code}"]["day"]
    return [(row[0], float(row[2])) for row in rows]


def _eastmoney(code: str) -> Closes:
    rows = _get(
        "https://push2his.eastmoney.com/api/qt/stock/kline/get", secid=f"124.HSCI{code}", klt=101, fqt=1, lmt=270, end="20500101",
        fields1="f1,f2,f3", fields2="f51,f53",
    ).json()["data"]["klines"]
    return [(row.split(",")[0], float(row.split(",")[1])) for row in rows]


def _jpx(code: int) -> Closes:
    body = _get("https://quote.jpx.co.jp/jpxhp/chartapi/jcgi/qjsonp.cgi", F="json/ja_idx_hist_d", quote=code).content.decode("cp932", "replace")
    rows = json.loads(body)["section1"]["data"][str(code)]["A_HISTDAYL"]
    return [(row[0].replace("/", "-"), float(row[4].replace(",", ""))) for row in rows if row[4]]


def _cnyes(code: int) -> Closes:
    now, zone = int(datetime.now(timezone.utc).timestamp()), timezone(timedelta(hours=8))
    data = _get(
        "https://ws.api.cnyes.com/ws/api/v1/charting/history", resolution="D", symbol=f"TWS:TSE{code:02d}:INDEX", to=now - 390 * 86400, **{"from": now},
    ).json()["data"]
    return sorted((datetime.fromtimestamp(stamp, zone).date().isoformat(), float(close)) for stamp, close in zip(data["t"], data["c"]) if close)


HISTORIES = {  # how to read one, {name: code}, how many at a time
    "중국": (_tencent, {name: code for code, name in SHENWAN.items()}, 6), "홍콩": (_eastmoney, {name: code for code, name in HANG_SENG.items()}, 2),
    "일본": (_jpx, TOPIX_CODES, 4), "대만": (_cnyes, TAIWAN_CODES, 4),
}


def through(closes: Closes, day: str, change: float | None, previous: str) -> Closes:
    """A history that ends with that day. Its past comes from the chart and the day itself from the
    exchange's own change, as the charts can be late; one that misses a session is not used."""
    past = [x for x in closes if x[0] < day]
    if change is not None and past and past[-1][0] == previous:
        return [*past, (day, past[-1][1] * (1 + change / 100))]
    return closes if closes and closes[-1][0] == day else []


def _keep(path: Path, value) -> None:
    try:
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    except OSError as exc:
        print(f"[업종 흐름] {path.name} 저장 실패: {type(exc).__name__}")


def asian_industries(country: str, day: str, changes: dict[str, float], previous: str = "") -> list[Industry]:
    """changes: the day's, as '상승/하락 섹터' shows them. The last histories read stand in for a source
    that does not answer, as long as they reach the session before."""
    reader, codes, at_once = HISTORIES[country]

    def read(name: str) -> Closes:
        for _ in range(2):
            try:
                return reader(codes[name])
            except (requests.RequestException, ValueError, KeyError, IndexError, TypeError):
                continue
        return []

    with ThreadPoolExecutor(at_once) as pool:
        found = {name: closes for name, closes in zip(codes, pool.map(read, codes)) if closes}
    try:
        kept = json.loads(HISTORY_KEPT[country].read_text(encoding="utf-8"))
    except (OSError, ValueError):
        kept = {}
    if len(found) < len(codes):
        print(f"[업종 흐름] {country} 과거 지수 {len(found)}/{len(codes)}개만 읽음, 나머지는 지난 자료")
    past = {name: found.get(name) or [tuple(x) for x in kept.get(name) or []] for name in codes}
    if not previous:
        ends = Counter(rows[-1][0] for closes in past.values() if (rows := [x for x in closes if x[0] < day]))
        previous = ends.most_common(1)[0][0] if ends else ""
    ready = {name: closes for name in codes if (closes := through(past[name], day, changes.get(name), previous))}
    if ready:
        _keep(HISTORY_KEPT[country], {**kept, **ready})
    return [_industry(name, closes, day) for name, closes in ready.items()] if len(ready) >= ENOUGH * len(codes) else []


# ── one market
def _ranked(industries: list[Industry], up: bool) -> list[Industry]:
    picked, used = [], Counter()
    for item in sorted((i for i in industries if i.month is not None), key=lambda i: i.month, reverse=up):
        if round(item.month, 1) * (1 if up else -1) > 0 and (not item.kind or used[item.kind] < PER_KIND):
            used[item.kind] += 1
            picked.append(item)
    return picked[:SHOWN]


def lines(industries: list[Industry], stocks: list[Stock], day: str, heading: str = HEADING) -> list[str]:
    """The block as it stands in the review; [] when there is nothing to show."""
    block = []
    if industries:
        highs = [i.name for i in sorted(industries, key=lambda i: -(i.month or 0)) if i.high]
        more = f" 외 {len(highs) - HIGHS}개" if len(highs) > HIGHS else ""
        block.append(f"• 52주 신고가 업종: {', '.join(highs[:HIGHS])}{more}" if highs else "• 52주 신고가 업종: 없음")
    if stocks:
        groups = {}
        for stock in sorted((s for s in stocks if at_high(s.closes, day)), key=lambda s: -s.worth):
            groups.setdefault(stock.industry, []).append(stock)
        count, ranked = sum(map(len, groups.values())), sorted(groups.items(), key=lambda g: (-len(g[1]), -sum(s.worth for s in g[1])))
        said, room = [], NAMES
        for name, part in ranked:
            named = part[:IN_ONE]
            if len(named) > room:
                break
            room -= len(named)
            said.append(f"{name}({', '.join(s.name for s in named)}{f' 외 {len(part) - len(named)}' if len(part) > len(named) else ''})")
        more = f" 외 {len(ranked) - len(said)}개 업종" if len(ranked) > len(said) else ""
        block.append(f"• 52주 신고가 종목(시총 상위 {len(stocks)}개 중 {count}개): {', '.join(said)}{more}" if count else f"• 52주 신고가 종목: 시총 상위 {len(stocks)}개 중 없음")
    if industries:
        say = lambda items: ", ".join(f"{i.name}({i.month:+.1f}%)" for i in items) or "없음"
        block += [f"• 최근 1개월 강세: {say(_ranked(industries, True))}", f"• 최근 1개월 약세: {say(_ranked(industries, False))}"]
    return [heading, *block] if block else []


def _build(country: str, day: str, changes: dict[str, float], funds: list, listed, display) -> list[str]:
    stocks, asked = [], 0
    try:
        stocks, asked = market(country, day, listed, display)
        stocks = [s for s in stocks if s.closes[-1][0] == day]
    except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
        print(f"[업종 흐름] {country} 종목 조회 실패: {type(exc).__name__}")
    if len(stocks) < ENOUGH * max(asked, 1):
        print(f"[업종 흐름] {country} 종목 {len(stocks)}/{asked}개만 읽어 종목 줄을 뺌")
        stocks = []
    if country == "한국":
        industries = korean_industries(stocks, day)
    elif country == "미국":
        industries = american_industries(funds, day)
        industries = industries if sum(i.month is not None for i in industries) >= ENOUGH * len(industries) else []
    else:
        sessions = Counter(s.closes[-2][0] for s in stocks if len(s.closes) > 1)
        industries = asian_industries(country, day, changes, sessions.most_common(1)[0][0] if sessions else "")
    print(f"[업종 흐름] {country} 업종 {len(industries)}개(신고가 {sum(i.high for i in industries)}) · 종목 {len(stocks)}/{asked}개")
    return lines(industries, stocks, day, HEADING_US if country == "미국" else HEADING)


# ── all markets
def _company(name: str) -> str:
    return re.sub(r"\([^()]*\)|\b(?:DRC|Class [A-Z])\b|\s", "", name)


def shared(markets: dict[str, list[Stock]], at) -> list[tuple[str, list[tuple[str, list[Stock], float]]]]:
    """[(industry, [(market, its stocks there, their share of its value)])] where at (a high, or a low) holds
    in several regions, the most widely shared first. Every market is as of its own last session."""
    found, home = {}, {}
    for country, stocks in markets.items():
        region, members = REGION.get(country, country), {}
        for stock in stocks:
            name = SHARED.get(stock.industry)
            if name and not stock.name.endswith("ADR") and home.setdefault(_company(stock.name), region) == region:
                members.setdefault(name, []).append(stock)
        for name, part in members.items():
            hit = sorted((s for s in part if at(s.closes, s.closes[-1][0])), key=lambda s: -s.worth)
            share = sum(s.worth for s in hit) / sum(s.worth for s in part)
            if hit and (share >= PART or len(hit) >= AT_LEAST and len(hit) >= PART * len(part)):
                found.setdefault(name, []).append((country, hit, share))
    regions = lambda where: len({REGION.get(country, country) for country, _, _ in where})
    return sorted(
        ((name, where) for name, where in found.items() if regions(where) >= REGIONS),
        key=lambda x: (-regions(x[1]), -sum(share for _, _, share in x[1])),
    )


def shared_lines(markets: dict[str, list[Stock]]) -> list[str]:
    missing = [country for country in COUNTRIES if country not in markets]
    block = [f"{HEADING_SHARED[:-1]}, {'·'.join(missing)} 제외)" if missing else HEADING_SHARED]
    for label, at in (("신고가", at_high), ("신저가", at_low)):
        found = shared(markets, at)
        for name, where in found[:TOP]:
            said = (f"{country}({hit[0].name}{f' 외 {len(hit) - 1}' if len(hit) > 1 else ''})" for country, hit, _ in where)
            block.append(f"• {label} {name}: {', '.join(said)}")
        if len(found) > TOP:
            rest = [name for name, _ in found[TOP:]]
            block.append(f"• {label} 그 밖: {', '.join(rest[:OTHERS])}{f' 외 {len(rest) - OTHERS}개' if len(rest) > OTHERS else ''}")
        if not found:
            block.append(f"• {label}: 없음")
    return block


def _compare(day: str, display: dict) -> list[str]:
    def read(country: str) -> tuple[str, list[Stock]]:
        try:
            stocks, asked = market(country, day, display=display.get(country))
        except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
            print(f"[공통 업종] {country} 조회 실패: {type(exc).__name__}")
            return country, []
        last = max(Counter(s.closes[-1][0] for s in stocks).items(), key=lambda x: x[1], default=("", 0))[0]
        if not last or len(stocks) < ENOUGH * asked or (Date.fromisoformat(day) - Date.fromisoformat(last)).days > STALE:
            print(f"[공통 업종] {country} 제외: {len(stocks)}/{asked}개, 마지막 거래일 {last or '없음'}")
            return country, []
        return country, [s for s in stocks if s.closes[-1][0] == last]

    with ThreadPoolExecutor(3) as pool:
        markets = {country: stocks for country, stocks in pool.map(read, COUNTRIES) if stocks}
    print("[공통 업종] " + " · ".join(f"{country} {stocks[0].closes[-1][0][5:]} {len(stocks)}개" for country, stocks in markets.items()))
    return shared_lines(markets) if len({REGION.get(country, country) for country in markets}) > REGIONS else []


# ── beside the rest of the review
def _later(label: str, work):
    """Begin now. What is returned gives the lines when called, or []: the review goes out either way."""
    done, began = [], time.monotonic()

    def run():
        try:
            done.append(work())
        except Exception as exc:  # noqa: BLE001
            print(f"[{label}] 건너뜀: {type(exc).__name__}: {exc}")

    thread = threading.Thread(target=run, daemon=True)
    thread.start()

    def finish() -> list[str]:
        thread.join(max(0.0, SECONDS - (time.monotonic() - began)))
        if thread.is_alive():
            print(f"[{label}] {SECONDS}초 안에 끝나지 않아 뺌")
        return done[0] if done else []

    return finish


def start(country: str, day: str, changes: dict[str, float] | None = None, funds: list = (), listed=None, display=None):
    """'업종 흐름' of a market for that session (YYYY-MM-DD)."""
    return _later(f"업종 흐름 {country}", lambda: _build(country, day, changes or {}, list(funds), listed, display))


def compare(day: str, display: dict | None = None):
    """'여러 시장 공통 업종' as of that day. display: {country: a stock's name as the review writes it}."""
    return _later("공통 업종", lambda: _compare(day, display or {}))
