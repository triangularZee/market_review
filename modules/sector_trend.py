"""'업종 흐름': the industries and the large stocks that closed at a 52-week high, and the industries
that gained and lost most over the last month. Until 2027-01-02 the review had the day's sectors only.

  industries  미국  the industry and theme ETFs of etf_flow
              한국  Naver's industries, put together here from the closes of their stocks; the month of each
                    stock is the exchange's own figure
              중국 Shenwan (Tencent) · 홍콩 Hang Seng Composite (Eastmoney) · 일본 TOPIX (the exchange) ·
              대만 the exchange's (Cnyes): the indices of '상승/하락 섹터', with a year of closes
  stocks      the largest by market value, grouped by industry; closes of one year from Yahoo. Korea's are
              the exchange's own (657 of 657 on 2026-12-30), while Naver's daily prices include after hours

A high is a close above every other one of the last 52 weeks; the same price again is not a new high.
A month is counted from the same day of the month before.
All of it is prices, so code writes the lines. The model is not shown them: a month's gain among the
day's changes would invite it to call it today's. What cannot be read leaves its own line out.
"""

from __future__ import annotations

import calendar
import json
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

HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
LOGS = Path(__file__).resolve().parents[1] / "logs"
KOREA_KEPT = LOGS / "korea_industries.json"
HISTORY_KEPT = {"중국": LOGS / "sectors_cn.json", "홍콩": LOGS / "sectors_hk.json", "일본": LOGS / "sectors_jp.json", "대만": LOGS / "sectors_tw.json"}
YAHOO = ("https://query1.finance.yahoo.com/v7/finance/spark", "https://query2.finance.yahoo.com/v7/finance/spark")
LARGEST = "https://api.stock.naver.com/stock/exchange/{}/marketValue"
INDUSTRIES = "https://m.stock.naver.com/api/stocks/industry"

HEADING = "업종 흐름 (52주 신고가는 종가 기준)"
HEADING_US = "업종 흐름 (업종 ETF, 52주 신고가는 종가 기준)"
LISTED = 120  # closes a stock or an index needs before its high means anything
SHOWN = 4  # industries on each side, as in '상승/하락 섹터'
HIGHS, NAMES, IN_ONE = 6, 10, 2  # industries at a high; stocks at a high that are named, and of one industry
ENOUGH = 0.9  # share of the stocks or indices that must have been read
SECONDS = 90  # the review does not wait longer for this, counted from the start; it is read beside the rest
FRESH_DAYS = 7
SMALLEST, MEMBERS, TOGETHER = 3e11, 3, 2e12  # Korea: won a stock must be worth; an industry needs so many stocks, worth so much
LIMIT = 0.31  # Korea: no stock can move more in a day, so a larger step is a halt or a price not adjusted yet
APART = 5.0  # %p between the day's change in the exchange's list and in the closes that means one is not adjusted; a dividend or a missing close takes less
US_KINDS = {"기술", "소비", "금융", "헬스케어", "산업", "전력", "에너지", "금속"}
PER_KIND = 2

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
# Naver's Korean industries under the names people use; small neighbours are put together.
KOREAN = {
    "반도체와반도체장비": "반도체", "전기제품": "2차전지", "전기장비": "전력기기", "전자장비와기기": "전자부품", "전자제품": "가전", "가정용기기와용품": "가전",
    "핸드셋": "휴대폰부품", "컴퓨터와주변기기": "휴대폰부품", "디스플레이패널": "디스플레이", "디스플레이장비및부품": "디스플레이", "사무용전자제품": "전자부품",
    "복합기업": "지주·복합기업", "우주항공과국방": "방산·우주항공", "석유와가스": "정유·가스", "에너지장비및서비스": "에너지장비", "양방향미디어와서비스": "인터넷",
    "게임엔터테인먼트": "게임", "방송과엔터테인먼트": "엔터·미디어", "광고": "엔터·미디어", "출판": "엔터·미디어", "생물공학": "바이오", "생명과학도구및서비스": "바이오",
    "건강관리장비와용품": "의료기기", "건강관리업체및서비스": "의료기기", "건강관리기술": "의료IT", "식품": "음식료", "음료": "음식료", "담배": "음식료",
    "해운사": "해운", "항공사": "항공", "항공화물운송과물류": "물류", "도로와철도운송": "물류", "운송인프라": "물류", "전기유틸리티": "전력·가스", "가스유틸리티": "전력·가스",
    "복합유틸리티": "전력·가스", "무선통신서비스": "통신", "다각화된통신서비스": "통신", "백화점과일반상점": "유통", "판매업체": "유통", "식품과기본식료품소매": "유통",
    "전문소매": "유통", "인터넷과카탈로그소매": "유통", "무역회사와판매업체": "상사", "섬유,의류,신발,호화품": "의류", "건축자재": "건자재", "건축제품": "건자재",
    "호텔,레스토랑,레저": "호텔·레저", "레저용장비와제품": "호텔·레저", "부동산": "리츠·부동산", "상업서비스와공급품": "상업서비스", "창업투자": "벤처캐피탈",
    "포장재": "포장·제지", "종이와목재": "포장·제지", "가구": "생활용품", "가정용품": "생활용품", "문구류": "생활용품", "교육서비스": "교육", "다각화된소비자서비스": "교육",
    "카드": "여신·기타금융", "기타금융": "여신·기타금융",
}
# The same for the industries Naver gives stocks abroad, by the code of the group. Others keep Naver's name.
ABROAD = {
    "50101010": "석탄", "50102010": "석유·가스", "50102020": "석유·가스", "50102030": "정유", "50103020": "유전서비스", "50103030": "석유·가스", "50201010": "신재생에너지",
    "51101010": "화학", "51101020": "화학", "51101030": "화학", "51101090": "화학", "51201010": "금·귀금속", "51201020": "철강", "51201030": "비철금속", "51201050": "비철금속",
    "51201060": "금·귀금속", "51201080": "광업", "51202010": "건자재", "51301020": "제지·포장", "51302010": "제지·포장", "52101010": "방산·항공우주", "52102010": "기계",
    "52102020": "기계", "52102030": "전기장비", "52102040": "전기장비", "52102050": "조선", "52201020": "건설", "52202010": "상사·도매", "52203010": "환경", "52203020": "상업서비스",
    "52203030": "상업서비스", "52203040": "상업서비스", "52203070": "상업서비스", "52405010": "물류", "52405020": "해운", "52405030": "물류", "52406010": "항공", "52406020": "철도·여객",
    "52407010": "공항·항만", "52407020": "공항·항만", "52407030": "철도·도로", "53101010": "자동차", "53101020": "자동차부품", "53101030": "자동차부품", "53202020": "의류·신발",
    "53202030": "의류·신발", "53203010": "주택건설", "53203020": "건자재", "53204030": "가전", "53205010": "레저용품", "53205020": "레저용품", "53301010": "호텔·레저",
    "53301020": "외식", "53301030": "카지노", "53301040": "호텔·레저", "53302010": "미디어", "53302020": "미디어", "53302030": "엔터테인먼트", "53402010": "소매", "53402020": "소매",
    "53403010": "소매", "53403020": "소매", "53403030": "소매", "53403040": "소매", "53403090": "소매", "54101010": "주류", "54101020": "주류", "54101030": "음료", "54102010": "식품",
    "54102020": "식품", "54102030": "담배", "54201020": "생활용품", "54301010": "소매", "54301020": "소매", "54401010": "복합기업", "55101010": "은행", "55101030": "여신금융",
    "55101050": "여신금융", "55102010": "증권", "55102020": "자산운용", "55102030": "자산운용", "55102050": "거래소", "55301010": "보험", "55301020": "보험", "55301030": "보험",
    "55301050": "보험", "56101010": "의료기기", "56101020": "의료기기", "56102010": "의료서비스", "56102020": "의료서비스", "56201040": "제약", "56202010": "바이오", "57101010": "반도체",
    "57101020": "반도체장비", "57102010": "통신장비", "57104010": "전자부품", "57105010": "사무기기", "57106010": "컴퓨터·서버", "57106020": "휴대폰", "57106030": "가전",
    "57107010": "컴퓨터·서버", "57201010": "IT서비스", "57201020": "소프트웨어", "57201030": "인터넷", "57301010": "핀테크", "57301030": "가상자산", "57401010": "통신", "57401020": "통신",
    "59101010": "전력", "59101020": "전력", "59102010": "가스", "59103010": "수도", "59104010": "전력", "60101010": "부동산", "60101020": "부동산", "60102020": "리츠", "60102030": "리츠",
    "60102040": "리츠", "63101010": "교육",
}

Closes = list[tuple[str, float]]  # (day, close), oldest first


@dataclass
class Stock:
    symbol: str  # Yahoo's
    name: str
    industry: str
    worth: float  # market value in the market's own money
    change: float | None = None  # % that day, from the exchange's list
    shares: float = 0  # Korea, whose list is a week old at most: worth is then counted from the day's close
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


def at_high(closes: Closes, day: str) -> bool:
    since = (Date.fromisoformat(day) - timedelta(weeks=52)).isoformat()
    year = [close for at, close in closes if since < at <= day]
    return len(year) >= LISTED and closes[-1][0] == day and year[-1] > max(year[:-1])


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


def _adjusted(stock: Stock) -> bool:
    """A split the closes do not know of yet would look like a high."""
    if len(stock.closes) < 2:
        return True
    step = stock.closes[-1][1] / stock.closes[-2][1] - 1
    return abs(step) <= LIMIT if stock.change is None else abs(step * 100 - stock.change) <= APART


def add_closes(stocks: list[Stock], day: str) -> list[Stock]:
    """The stocks that traded that day, with a year of closes."""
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
    return [s for s in stocks if s.closes and s.closes[-1][0] == day and _adjusted(s)]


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
                name = re.sub(r" Class [A-C]$", "", str(row.get("stockName") or "").strip()) if country == "미국" else str(row.get("stockName") or "").strip()
                if row.get("stockEndType") == "stock" and symbol and name and "우선주" not in name and name not in seen:  # 알파벳 is two shares of one company
                    seen.add(name)
                    industry = ABROAD.get(str(group.get("code"))) or str(group.get("industryGroupKor") or "기타")
                    change = row.get("fluctuationsRatioRaw")
                    stocks.append(Stock(symbol, name, industry, float(row.get("marketValueRaw") or 0), None if change is None else float(change)))
    return stocks


def korean() -> list[Stock]:
    """Every KOSPI and KOSDAQ company worth 3,000억원, with its industry. Read once a week: it takes
    about a hundred pages. Preferred shares and shell companies are left out."""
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
                    rows.append([row["itemCode"] + (".KS" if market == "KOSPI" else ".KQ"), row["stockName"], KOREAN.get(group["name"], group["name"]), worth, worth / price])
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


def taiwanese(listed: dict, shares: dict[str, float], industry_of) -> list[Stock]:
    """The largest of the exchange's own table of the day: {code: (name, close, change)}. Receipts of
    foreign shares (91...) are left out: the count beside them is that of the company's own shares."""
    found = []
    for code, (name, close, moved) in listed.items():
        try:
            price, step = (float(str(x).replace(",", "")) for x in (close, moved))
            if not code.startswith("91"):
                found.append(Stock(f"{code}.TW", name, industry_of(name) or "기타", price * shares[code], 100 * step / (price - step)))
        except (KeyError, ValueError, ZeroDivisionError):
            continue
    return sorted(found, key=lambda s: -s.worth)[:TAIWAN_LARGEST]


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
    members, months = {}, {}
    for stock in stocks:
        if len(stock.closes) >= LISTED:
            members.setdefault(stock.industry, []).append(stock)
    try:
        from krx_collector import get_period_changes

        months = get_period_changes((Date.fromisoformat(month_before(day)) + timedelta(days=1)).strftime("%Y%m%d"), day.replace("-", ""))
    except Exception as exc:  # noqa: BLE001  the closes can tell as well
        print(f"[업종 흐름] 거래소 기간 등락률 조회 실패: {type(exc).__name__}, 종가로 계산")

    def month(part: list[Stock], index: Closes) -> float | None:
        known = [(s.worth, months[s.symbol[:6]]) for s in part if months.get(s.symbol[:6], -100) > -100]
        if sum(worth for worth, _ in known) < ENOUGH * sum(s.worth for s in part):
            return gain(index, day)
        return (sum(worth for worth, _ in known) / sum(worth / (1 + change / 100) for worth, change in known) - 1) * 100

    return [
        Industry(name, month(part, index), at_high(index, day)) for name, part in members.items()
        if len(part) >= MEMBERS and sum(s.worth for s in part) >= TOGETHER and (index := together(part))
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


# ── the lines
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
    asked, stocks = [], []
    try:
        asked = korean() if country == "한국" else listed() if country == "대만" else largest(country)
        stocks = add_closes(asked, day)
        for stock in stocks:  # CCB(중국건설은행) stands inside brackets here
            stock.name = re.sub(r"(?<=.)\([^()]*\)", "", display(stock.name) if display else stock.name).strip()
    except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
        print(f"[업종 흐름] {country} 종목 조회 실패: {type(exc).__name__}")
    if len(stocks) < ENOUGH * max(len(asked), 1):
        print(f"[업종 흐름] {country} 종목 {len(stocks)}/{len(asked)}개만 읽어 종목 줄을 뺌")
        stocks = []
    if country == "한국":
        industries = korean_industries(stocks, day)
    elif country == "미국":
        industries = american_industries(funds, day)
        industries = industries if sum(i.month is not None for i in industries) >= ENOUGH * len(industries) else []
    else:
        sessions = Counter(s.closes[-2][0] for s in stocks if len(s.closes) > 1)
        industries = asian_industries(country, day, changes, sessions.most_common(1)[0][0] if sessions else "")
    print(f"[업종 흐름] {country} 업종 {len(industries)}개(신고가 {sum(i.high for i in industries)}) · 종목 {len(stocks)}/{len(asked)}개")
    return lines(industries, stocks, day, HEADING_US if country == "미국" else HEADING)


def start(country: str, day: str, changes: dict[str, float] | None = None, funds: list = (), listed=None, display=None):
    """Begin reading for that session (YYYY-MM-DD) while the rest of the review is collected. What is
    returned gives the lines when called, or []: the review goes out either way.
    listed: () -> the stocks of Taiwan. display: a stock's name as the rest of the review writes it."""
    done, began = [], time.monotonic()

    def work():
        try:
            done.append(_build(country, day, changes or {}, list(funds), listed, display))
        except Exception as exc:  # noqa: BLE001
            print(f"[업종 흐름] {country} 건너뜀: {type(exc).__name__}: {exc}")

    thread = threading.Thread(target=work, daemon=True)
    thread.start()

    def finish() -> list[str]:
        thread.join(max(0.0, SECONDS - (time.monotonic() - began)))
        if thread.is_alive():
            print(f"[업종 흐름] {country} {SECONDS}초 안에 끝나지 않아 뺌")
        return done[0] if done else []

    return finish
