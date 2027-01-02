"""What the writer of a structured review is given: a quote table and numbered sources.

Both are made by code and nothing here judges meaning. A source is kept or dropped by its date,
its outlet, the stock it was searched for and whether it repeats another one. What a source
says, and whether it explains a move, is for the model (modules/structured.py).

A review is {"title", "date", "sections": [...]}. A section holds one country:
  quotes   name -> {"change", "kind", "level"}: the only names and changes the review may show
  alias    other spellings -> name
  sources  "UT1" -> {"tag", "text", "explains", "about"}
  before   lines laid out by code (indices, sectors, flows, TOP10, ETF table), as the review has always had them
  themes   (US) the ETFs the stock review is built around, with the stocks they hold
  funds    (Korea) ETFs the sources name; the Korean review does not write about them
  leaders  the most traded stocks, to mention when nothing explains a large move
  top      (not US) the TOP10, whose reasons come first
  figures  (China) amounts the code adds up itself, printed right under the indices
  trend    lines about 52-week highs and the last month by industry, and about the industries several markets
           share (sector_trend), printed under the day's sectors; the model is not shown them
Everything is plain JSON, so a day can be saved and replayed (main.py --save-dir).
"""

from __future__ import annotations

import json
import re
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from difflib import SequenceMatcher
from email.utils import parsedate_to_datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import requests

from modules import asia_reasons, asia_sectors, etf_flow, etf_holdings, korea, other, quote_check, sector_trend, stock_headlines, telegram_digest, us
from modules.asia_local_news import LOCAL_SOURCES
from modules.asia_mover_news import _changes
from modules.formatting import _format_text_number

KST = ZoneInfo("Asia/Seoul")
LETTER = {"미국": "U", "한국": "K", "중국": "C", "홍콩": "H", "일본": "J", "대만": "W"}
CODE = {"미국": {"US"}, "한국": {"KR"}, "중국": {"CN"}, "홍콩": {"HK"}, "일본": {"JP"}, "대만": {"TW"}}
KIND = {"recap": "마감 정리", "reason": "이유 글", "news": "소식", "event": "소식", "opinion": "의견", "report": "증권사 의견"}
WHEN = {"overnight": "개장 전", "intraday": "장중", "after_close": "마감 뒤"}
HEADLINES, PER_OUTLET = 40, 8  # per country
ALIKE = 0.8  # two spellings of one stock: 0.88-0.95 on 12/24 and 12/28, other stocks with the same change at most 0.38
MOST_TRADED = "https://m.stock.naver.com/api/stocks/priceTop/{}"
BASIC = "https://m.stock.naver.com/api/stock/{}/basic"
NAMES_READ = Path(__file__).resolve().parents[1] / "logs" / "taiwan_names.json"
TAIWAN_INDUSTRY = {  # the exchange's codes
    "01": "시멘트", "02": "식품", "03": "플라스틱", "04": "섬유", "05": "기계", "06": "전선", "08": "유리·세라믹", "09": "제지", "10": "철강", "11": "고무",
    "12": "자동차", "14": "건설", "15": "해운·항공", "16": "관광", "17": "금융", "18": "유통", "21": "화학", "22": "바이오·의료", "23": "전력·가스", "24": "반도체",
    "25": "컴퓨터·주변기기", "26": "광전", "27": "통신장비", "28": "전자부품", "29": "전자유통", "30": "정보서비스", "31": "기타 전자", "32": "문화콘텐츠",
    "33": "농업기술", "35": "친환경·에너지", "36": "디지털·클라우드", "37": "스포츠·레저", "38": "생활용품",
}
TAIWAN_SHARES = ("公司代號", "已發行普通股數或TDR原股發行股數")  # code and shares issued, in the first of these
TAIWAN_NAMES = (  # official lists: company short name, English short name
    ("https://openapi.twse.com.tw/v1/opendata/t187ap03_L", "公司簡稱", "英文簡稱", "產業別"),
    ("https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O", "CompanyAbbreviation", "Symbol", "SecuritiesIndustryCode"),
)
SECTOR_FUNDS = ("XLK", "XLC", "XLY", "XLP", "XLF", "XLRE.K", "XLV", "XLI", "XLB", "XLU", "XLE")
SHORT = {"AMD(어드밴스드 마이크로 디바이시스)": "AMD", "제너럴 모터스 컴퍼니": "GM", "누": "누 홀딩스"}  # names too long to print beside a number
TAIL = re.compile(r"(?<=..) (?:Class [A-C]|컴퍼니|글로벌|홀딩스|그룹|코퍼레이션)$")


# ── a section
def plain(name: str) -> str:
    return re.sub(r"[\s·.,\-'&()]", "", str(name)).lower()


def new_section(country: str, date: str = "") -> dict:
    return {"country": country, "date": date, "quotes": {}, "alias": {}, "sources": {}, "before": [], "themes": [], "funds": [], "leaders": [], "top": [], "figures": [], "trend": []}


def _short(name: str) -> str:
    """An American company as the review writes it."""
    return SHORT.get(name) or TAIL.sub("", name)


def number(value) -> float | None:
    found = pd.to_numeric(re.sub(r"[,%+\s▲]", "", str(value)), errors="coerce")
    return None if pd.isna(found) else float(found)


def quote(section: dict, name: str, change, kind: str, level: str = "", also=(), industry: str = "") -> str | None:
    """Add a name with its change; the same thing under another spelling becomes an alias."""
    full, change = str(name).strip(), number(change)
    if not plain(full) or change is None:
        return None
    name = _short(full) if section["country"] == "미국" else SHORT.get(full) or full
    known = section["alias"].get(plain(name))
    if not known:
        section["quotes"][name] = {"change": round(change, 2), "kind": kind, "level": level} | ({"industry": industry} if industry else {})
        known = name
    for spelling in (name, full, *also):
        if len(plain(spelling)) >= 2:
            section["alias"].setdefault(plain(spelling), known)
    return known


def source(section: dict, letter: str, tag: str, text: str, explains: bool = True, about=()) -> None:
    text = re.sub(r"[ \t]+", " ", str(text)).strip()
    if text:
        prefix = LETTER[section["country"]] + letter
        count = sum(key.startswith(prefix) for key in section["sources"])
        section["sources"][f"{prefix}{count + 1}"] = {
            "tag": tag, "text": text, "explains": explains, "about": [name for name in about if name],
        }


def stock_story(section: dict, tag: str, title: str, summary: str, name: str) -> None:
    """A headline found for a stock. The same one found for another stock is one source about both."""
    for key, item in section["sources"].items():
        if key[1] == "S" and plain(item["text"].split(" — ")[0]) == plain(title):
            item["about"] += [name] if name not in item["about"] else []
            return
    source(section, "S", tag, title + (f" — {summary}" if summary else ""), about=[name])


def show(name: str, section: dict) -> str:
    change = section["quotes"][name]["change"]
    return f"{name}({change:+.2f}%)" if change else f"{name}(0.00%)"


# ── sources
def _clock(article: dict) -> str:
    try:
        return f"{parsedate_to_datetime(article['date']).astimezone(KST):%H:%M}"
    except (KeyError, TypeError, ValueError):
        return ""


def headlines(section: dict, articles: list[dict], outlets, date: str, about=(), told=()) -> None:
    """Same day, a listed outlet, not a repeat of another or of what is already told."""
    kept, per = [], {}
    for article in articles:
        name = re.sub(r"\.com$", "", str(article.get("source", "")).strip())
        title = str(article.get("title", "")).strip().removesuffix(f" - {article.get('source', '')}").strip()
        outlet = next((o for o in outlets if o.casefold() in name.casefold()), None) if outlets else name
        if not title or not outlet or article.get("published_date") != date or per.get(outlet, 0) >= PER_OUTLET:
            continue
        if len(kept) >= HEADLINES or stock_headlines.repeats(title, [*told, *kept]):
            continue
        kept.append(title)
        per[outlet] = per.get(outlet, 0) + 1
        summary = str(article.get("summary", "")).strip()
        source(section, "N", " ".join(x for x in ("기사", name, _clock(article)) if x),
               title + (f" — {summary}" if summary else ""), about=about)


def telegram(section: dict, doc: dict | None) -> None:
    """Posts picked for this country. Files from before the AI selection keep China and Taiwan apart."""
    old = {"중국": "china", "홍콩": "china", "대만": "taiwan"}.get(section["country"])
    items = list((doc or {}).get(old) or []) if old else []
    for item in (doc or {}).get("items") or []:
        market = item.get("market")
        if market in CODE[section["country"]] or (not market and section["country"] in {"미국", "한국"}):
            items.append(item)
    for item in sorted(items, key=lambda x: x.get("kind") != "recap"):
        kind = KIND.get(item.get("type"), "") or KIND.get(item.get("kind"), "소식")
        recap = item.get("kind") == "recap"
        seen = str(item.get("first_seen", ""))
        at = seen[11:16] if seen[:10] == section["date"] else f"{seen[5:10].replace('-', '/')} {seen[11:16]}"
        tag = f"{kind} {WHEN.get(item.get('segment'), '')} {at}".strip()
        # The text is an extract; these names stand in the whole post (checked where it was picked).
        about = [] if recap else [x["name"] for x in [*(item.get("tickers") or []), *(item.get("moves") or [])]]
        source(section, "T", tag, item.get("text_internal", ""), explains=recap or bool(item.get("usable_as_cause")), about=about)


def filings(section: dict, doc: dict | None) -> None:
    for item in (doc or {}).get("filings") or []:
        when = item.get("segment")
        source(section, "F", f"회사 공시 {WHEN.get(when, '')}", f"{item.get('name')}: {item.get('text')}",
               explains=when != "after_close", about=[item.get("name")])


def named_in(section: dict) -> list[tuple[str, float | None]]:
    """[(name as written, change as written)] for stocks the Telegram posts name beside a change."""
    found = {}
    for key, item in section["sources"].items():
        if key[1] == "T":
            for match in quote_check.NAMED.finditer(item["text"]):
                found.setdefault(match[1].strip(), float(match[2]))
    return list(found.items())


def _alike(written: str, listed: str) -> float:
    """How close two spellings are, letter by letter. A post may leave out the end of a name."""
    a, b = (unicodedata.normalize("NFD", plain(name)) for name in (written, listed))
    return max(SequenceMatcher(None, a, part, autojunk=False).ratio() for part in (b, b[: len(a) + 1]))


def respelled(section: dict) -> None:
    """A post writes 서클인터넷(-3.40%) where the table has 써클 인터넷 -3.40%. The same change and nearly the
    same name are the same stock, so the spelling becomes an alias. Without it the reasons the post gave
    for 써클 and 로얄 캐리비안 (로열캐리비안) were left out as being about no stock of ours (12/28)."""
    for written, said in named_in(section):
        tries = [name for name in quote_check._names(written) if len(plain(name)) >= 2]
        if not tries or any(plain(name) in section["alias"] for name in tries):
            continue
        close = {}
        for listed, q in section["quotes"].items():
            if q["kind"] == "종목" and abs(q["change"] - said) < 0.025:
                score, name = max(((_alike(name, listed), name) for name in tries), default=(0, ""))
                if score >= ALIKE:
                    close[listed] = name
        if len(close) == 1:  # two that fit would be a guess
            listed, name = close.popitem()
            section["alias"][plain(name)] = listed
            continue
        # 메타플랫폼(-1.06%) for 메타 -1.06%, HP엔터(-1.96%) for 휴렛패커드 엔터프라이즈 -1.96%: exactly the same
        # change and a word in common that is not one of many names' (테크놀로지).
        same = {}
        for listed, q in section["quotes"].items():
            if q["kind"] == "종목" and abs(q["change"] - said) < 0.005:
                for word in listed.split():
                    start = word[:2]
                    if len(start) == 2 and start in plain(tries[-1]) and sum(start in n for n, x in section["quotes"].items() if x["kind"] == "종목") <= 5:
                        same[listed] = tries[-1]
        if len(same) == 1:
            listed, name = same.popitem()
            section["alias"][plain(name)] = listed


def not_that_ticker(section: dict) -> None:
    """MS(-0.62%) in a Korean post is Microsoft; the ticker MS is 모간스탠리 -0.42%. Two letters beside
    another change do not name the stock of that ticker."""
    for written, said in named_in(section):
        short = plain(written.split()[-1]) if written.split() else ""
        listed = section["alias"].get(short)
        if re.fullmatch(r"[a-z]{1,2}", short) and listed and plain(listed) != short and abs(section["quotes"][listed]["change"] - said) > 0.1:
            del section["alias"][short]


SECTORS = "상승/하락 섹터"


def sector_lines(changes: dict[str, float]) -> list[str]:
    """'상승/하락 섹터' with the four largest moves on each side."""
    say = lambda items: ", ".join(f"{name}({etf_flow._percent(change)})" for name, change in items) or "없음"
    ranked = sorted(changes.items(), key=lambda item: -item[1])
    return ["", SECTORS, f"• 상승: {say([x for x in ranked if x[1] > 0][:4])}", f"• 하락: {say([x for x in ranked[::-1] if x[1] < 0][:4])}"]


# ── Korea
def korean_sectors(date: str) -> dict[str, float]:
    """KOSPI sector indices at the close; {} when the exchange cannot be read."""
    try:
        from krx_collector import get_sector_changes

        return get_sector_changes(date.replace("-", ""))
    except Exception as exc:  # noqa: BLE001  the review goes out without this block
        print(f"[재료] 업종지수 조회 실패: {type(exc).__name__}: {exc}")
        return {}


def _listed_as(code: str) -> str:
    """"stock", "etf" and so on; "" when the quote service does not say."""
    for _ in range(2):
        try:
            response = requests.get(BASIC.format(code), headers=quote_check.HEADERS, timeout=8)
            response.raise_for_status()
            return str(response.json().get("stockEndType") or "")
        except (requests.RequestException, ValueError, AttributeError):
            continue
    return ""


def _domestic_code(name: str) -> tuple[str, str] | None:
    try:
        response = requests.get(quote_check.SEARCH, params={"q": name, "target": "stock"}, headers=quote_check.HEADERS, timeout=8)
        response.raise_for_status()
        for item in response.json().get("items", []):
            if item.get("nationCode") == "KOR" and plain(item.get("name")) == plain(name):
                return item["name"], item["code"]
    except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError):
        pass
    return None


def most_traded() -> dict[str, str]:
    """{name: code} of the stocks with the largest turnover, without funds. Their changes on this
    page are after-hours ones, so only the names are taken."""
    found = {}
    for market, count in (("KOSPI", 25), ("KOSDAQ", 20)):
        try:
            response = requests.get(MOST_TRADED.format(market), params={"page": 1, "pageSize": 60}, headers=quote_check.HEADERS, timeout=10)
            response.raise_for_status()
            rows = [x for x in response.json()["stocks"] if x.get("stockEndType") == "stock"]
        except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
            print(f"[재료] {market} 거래대금 상위 조회 실패: {type(exc).__name__}")
            continue
        found.update({x["stockName"]: x["itemCode"] for x in rows[:count]})
    return found


def korea_section(data: dict, doc: dict | None, date: str) -> dict:
    section = new_section("한국", date)
    indices = []
    for _, row in _rows(data.get("global_indicators")):
        name, level = str(row.get("종목명", "")).strip(), _format_text_number(row.get("현재가", ""), 2)
        if row.get("분류") == "국내지수":
            if quote(section, name, row.get("등락률(%)"), "지수", level):
                indices.append(f"• {name} {level} ({section['quotes'][name]['change']:+.2f}%)")
        elif name == "미국 USD":
            if quote(section, "원/달러 환율", row.get("등락률(%)"), "환율·상품", level, also=("원달러 환율", "달러/원 환율")):
                indices.append(f"• 원/달러 환율 {level} ({section['quotes']['원/달러 환율']['change']:+.2f}%)")
        elif "고시" in name:
            indices.append(f"• 원/달러 환율(고시) {level}원")
    investor = data.get("investor") or {}
    flows = [f"• {line[2:]}" for line in korea._latest_market_flow(investor) if line.startswith("- ") and "데이터 없음" not in line]
    program = [f"- {line[2:].replace(' 프로그램:', '')}" for line in korea._latest_program_flow(investor) if line.startswith("- ")]
    if program:
        flows += ["• 프로그램:", *program]
    for line in korea._top5_by_investor(investor):
        if line.startswith("- "):
            flows.append("• 국내 통합 " + re.sub(r", [+-]?\d+(?:\.\d+)?%\)", ")", line[2:]))
    sectors = korean_sectors(date)
    for name, change in sectors.items():
        quote(section, f"{name} 업종", change, "업종", also=(name,))
    section["before"] = ["주요 지수:", *indices] + (sector_lines(sectors) if sectors else []) + (["", "수급", *flows] if flows else [])

    codes = {}
    for key, frame in investor.items():
        if key.startswith("0795_"):
            for _, row in _rows(frame):
                if quote(section, row.get("종목명", ""), row.get("등락률"), "종목"):
                    codes[plain(row["종목명"])] = str(row.get("종목코드", ""))
    telegram(section, doc)
    filings(section, doc)
    traded = most_traded()
    wanted = traded | {item["name"]: item["code"] for item in (doc or {}).get("filings") or []}
    for item in (doc or {}).get("items") or []:
        wanted.update({t["name"]: t["code"] for t in item.get("tickers") or []})
        wanted.update(item.get("priced") or {})
    spoken = {name: quote_check._names(name) for name, _ in named_in(section)}
    for item in (doc or {}).get("items") or []:
        if item.get("market") == "KR":
            spoken.update({move["name"]: [move["name"]] for move in item.get("moves") or []})
    with ThreadPoolExecutor(6) as pool:
        tries = [n for names in spoken.values() for n in names if n not in wanted and plain(n) not in section["alias"]]
        looked = dict(zip(tries, pool.map(_domestic_code, tries)))
    also = {}
    for names in spoken.values():
        written = next((n for n in names if looked.get(n)), None)  # "TIGER 반도체" before "반도체"
        if written:
            listed, code = looked[written]
            wanted.setdefault(listed, code)
            also.setdefault(listed, []).append(written)
    unsure = [name for name in wanted if name not in traded]
    with ThreadPoolExecutor(6) as pool:
        listed_as = dict(zip(unsure, pool.map(lambda n: _listed_as(wanted[n]), unsure)))
    section["funds"] = [name for name, kind in listed_as.items() if kind not in {"stock", ""}]
    for name, kind in listed_as.items():
        if kind != "stock":  # not known to be a company: it gets no quote, so it cannot be written about
            del wanted[name]
    changes = telegram_digest.fetch_changes(sorted(set(wanted.values())), date.replace("-", ""))
    for name, code in wanted.items():
        quote(section, name, changes.get(code), "종목", also=also.get(name, ()))
    section["leaders"] = [name for name, q in section["quotes"].items() if q["kind"] == "종목"]
    section["top"] = [name for name in traded if name in section["quotes"]][:10]
    headlines(section, [a for articles in (data.get("headlines") or {}).values() for a in articles], korea.KOREA_PREFERRED_SOURCES, date)
    movers = {n: {"english": n, "code": "", "change": q["change"]} for n in section["leaders"] if abs((q := section["quotes"][n])["change"]) >= 2}
    for name, articles in stock_headlines.fetch(movers, date, "한국").items():
        for article in articles:
            stock_story(section, f"종목 기사 {article['source']} {article['at']}", article["title"], "", name)
    return section


# ── United States
def _rows(frame):
    return frame.iterrows() if isinstance(frame, pd.DataFrame) and not frame.empty else ()


def _ranked(frame, count: int) -> list:
    rows = [(number(row.get("거래대금")) or 0.0, i, row) for i, row in _rows(frame)]
    return [row for _, _, row in sorted(rows, key=lambda x: -x[0])[:count]]


def themes(section: dict, funds: list, by_symbol: dict[str, str], quotes, movers: dict | None = None) -> None:
    """The leading ETFs with the stocks they hold. Weight times change says which of them moved the fund."""
    leading = etf_flow.leading(funds)
    held = etf_holdings.fetch([fund.symbol for fund, _ in leading])
    missing = sorted({t for rows in held.values() for t, _ in rows if t not in by_symbol and re.fullmatch(r"[A-Z]{1,5}(?:[.-][A-Z])?", t)})
    with ThreadPoolExecutor(8) as pool:
        for ticker, found in zip(missing, pool.map(quotes.stock, missing)):
            if found and found[2]:
                by_symbol[ticker] = quote(section, found[0], found[1], "종목", also=(ticker,)) or ""
    for fund, why in leading:
        members = [[by_symbol[t], weight] for t, weight in held.get(fund.symbol, []) if by_symbol.get(t)]
        section["themes"].append({
            "name": section["alias"].get(plain(f"{fund.name} ETF")) or section["alias"].get(plain(f"{fund.name} 업종")),
            "label": f"{fund.name} {fund.symbol}", "times": round(fund.times, 1) if fund.times else None, "why": why, "members": members,
        })
        for name, _ in members:
            if movers is not None and abs(section["quotes"][name]["change"]) >= 2:
                movers.setdefault(name, {"english": "", "code": next(t for t, n in by_symbol.items() if n == name), "change": section["quotes"][name]["change"]})


def us_section(data: dict, doc: dict | None, date: str, quotes=None) -> dict:
    section, quotes = new_section("미국", date), quotes or quote_check.Quotes(date.replace("-", ""))
    indices = []
    for _, row in _rows(data.get("global_indicators")):
        name, level, kind = str(row.get("종목명", "")).strip(), _format_text_number(row.get("현재가", ""), 2), str(row.get("분류", ""))
        main = "미국" in kind or "VIX" in name
        if main or kind in {"환율", "금속", "에너지"} and "KRW" not in str(row.get("코드", "")):  # "일본 JPY" there is the yen in won
            if quote(section, name, row.get("등락률(%)"), "지수" if main else "환율·상품", level) and main:
                indices.append(f"• {name} {section['quotes'][name]['change']:+.2f}%({level})")
    for name, also in (("필라델피아 반도체지수", ("필라델피아 반도체", "SOX")), ("러셀2000", ("러셀 2000 지수",))):
        quote(section, name, quotes.index(plain(name).replace("지수", "")), "지수", also=also)  # for the text; the list keeps its four
    section["before"] = ["주요 지수:", *indices]

    funds = {fund.code: fund for fund in data.get("etf_funds") or []}
    for code, fund in funds.items():
        kind = "업종" if code in SECTOR_FUNDS else "ETF"
        quote(section, f"{fund.name} {kind}", fund.change, kind, also=(fund.symbol,))
    sectors = sorted((funds[c] for c in SECTOR_FUNDS if c in funds), key=lambda f: -f.change)
    if len(sectors) >= 9:
        section["before"] += sector_lines({f.name: f.change for f in sectors})

    movers, tops, by_symbol = {}, [], {}
    for label, key in (("NASDAQ", "stock_nasdaq"), ("NYSE", "stock_nyse")):
        top = _ranked(data.get(key), 100)
        names = [quote(section, r.get("종목명", ""), r.get("등락률"), "종목", also=(r.get("영문명", ""), r.get("심볼", ""))) for r in top]
        by_symbol.update({str(r.get("심볼", "")): n for r, n in zip(top, names) if n})
        shown = [n for n in names if n][:10]
        section["leaders"] += shown
        tops += [f"{label} 거래대금 TOP10: {us._top_value_line(data.get(key), 10)}"] if shown else []
        for rank, (name, row) in enumerate(zip(names, top)):
            change = section["quotes"][name]["change"] if name else 0
            if name and (rank < 12 and abs(change) >= 1 or rank < 60 and abs(change) >= 3):
                movers.setdefault(name, {"english": str(row.get("영문명", "")), "code": str(row.get("심볼", "")), "change": change})
    section["before"] += ["", *tops] if tops else []
    if data.get("etf_flow"):
        section["before"] += ["", data["etf_flow"]]

    themes(section, list(funds.values()), by_symbol, quotes, movers)
    telegram(section, doc)
    respelled(section)
    _look_up(section, doc, quotes)
    not_that_ticker(section)
    headlines(section, [a for articles in (data.get("headlines") or {}).values() for a in articles], us.US_PREFERRED_SOURCES, date)
    for name, articles in stock_headlines.fetch(movers, date).items():
        for article in articles:
            stock_story(section, f"종목 기사 {article['source']} {article['at']}", article["title"], "", name)
    return section


def _look_up(section: dict, doc: dict | None, quotes) -> None:
    """Quotes for the stocks that the posts name and the most-traded lists do not have."""
    spoken = {name: (quote_check._names(name), said) for name, said in named_in(section)}
    for item in (doc or {}).get("items") or []:
        for move in item.get("moves") or []:
            names = [move["ticker"], move["name"]] if move["ticker"] else [move["name"]]
            known = next((section["alias"][plain(n)] for n in names if plain(n) in section["alias"]), None)
            if known:  # the ticker is in the table: let the post's own spelling answer to it as well
                section["alias"].setdefault(plain(move["name"]), known)
            else:
                spoken.setdefault(move["name"], (names, None))
    left = {name: tries for name, tries in spoken.items() if not any(plain(n) in section["alias"] for n in tries[0])}
    with ThreadPoolExecutor(6) as pool:
        list(pool.map(lambda tries: [quotes.stock(n) for n in tries[0]], left.values()))
    for names, said in left.values():
        for name in names:
            found = quotes.stock(name)
            if found and (found[2] or said is not None and abs(found[1] - said) < 0.025):
                quote(section, found[0], found[1], "종목", also=(name,) if said is not None else names)
                break


# ── Asia
def taiwan_names() -> dict[str, str]:
    """{Chinese: English} short names. The last lists read stand in for one that does not answer."""
    try:
        names = json.loads(NAMES_READ.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        names = {}
    before = dict(names)
    for url, local, english, industry in TAIWAN_NAMES:
        try:
            response = requests.get(url, headers=quote_check.HEADERS, timeout=15)
            response.raise_for_status()
            rows = response.json()
            names.update({str(x[local]).strip(): str(x[english]).strip() for x in rows if str(x.get(english, "")).strip()})
            # kept in the same list under a key no company can have
            names.update({f"업종:{str(x[local]).strip()}": kind for x in rows if (kind := TAIWAN_INDUSTRY.get(str(x.get(industry, "")).strip().zfill(2)))})
            names.update({f"주식수:{x[code]}": str(x[shares]) for code, shares in [TAIWAN_SHARES] for x in rows if number(x.get(shares))})
        except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
            print(f"[재료] 대만 영문 이름 조회 실패: {type(exc).__name__}, 지난 목록 {len(before)}개를 씀")
    if names != before:
        try:
            NAMES_READ.parent.mkdir(exist_ok=True)
            NAMES_READ.write_text(json.dumps(names, ensure_ascii=False), encoding="utf-8")
        except OSError as exc:
            print(f"[재료] 대만 영문 이름 저장 실패: {type(exc).__name__}")
    return names


def asia_section(country: str, data: dict, doc: dict | None, date: str, stories: list[dict] = (), trends: dict | None = None) -> dict:
    """stories: articles that say why a stock moved (asia_reasons). trends: where the reading of
    sector_trend is left, which goes on while the next country is collected."""
    section, official = new_section(country, date), taiwan_names() if country == "대만" else {}

    def display(name) -> str:
        shown = other._display_name(name)
        shown = official.get(shown, shown) if shown == str(name).strip() else shown
        return shown if re.search(r"[가-힣]", shown) else re.sub(r"\s+Co\.?,? Ltd\.?(?: Class [A-Z])?$", "", shown)

    def line_of(name, given="") -> str:
        return str(given or "").strip() or official.get(f"업종:{str(name).strip()}", "")

    indicators, frames = data.get("global_indicators"), {m: (data.get("markets") or {}).get(m) for m in other.COUNTRY_MARKETS[country]}
    taiex = next((frame.attrs["taiex"] for frame in frames.values() if isinstance(frame, pd.DataFrame) and frame.attrs.get("taiex")), None)
    if country == "대만" and taiex:
        quote(section, "TAIEX", taiex.get("change_pct"), "지수", other._format_level(taiex.get("value", "")), also=("가권지수", "加權指數"))
    for _, row in _rows(indicators):
        name = str(row.get("종목명", "")).strip()
        if any(word in name or word in str(row.get("코드", "")) for word in other.COUNTRY_INDEX_KEYWORDS.get(country, [])):
            quote(section, name, row.get("등락률(%)"), "지수", _format_text_number(row.get("현재가", ""), 2))
    line = other._country_index_line(country, indicators, taiex)
    section["before"] = ["주요 지수:"] + ([line.replace("- 주요 지수: ", "• ")] if line else [])
    tops, sectors, by_code, listed = [], asia_sectors.fetch(country, date), {}, {}
    section["figures"] = asia_sectors.turnover(country, date)
    for market, frame in frames.items():
        if not isinstance(frame, pd.DataFrame) or frame.empty:
            continue
        sectors.update(frame.attrs.get("sectors") or [])  # Taiwan: the exchange's own
        column = next((c for c in ("거래대금", "거래대금(TWD)") if c in frame.columns), None)
        table = frame.assign(_change=_changes(frame))
        if column:
            table = table.assign(_value=table[column].map(lambda v: number(v) or 0.0)).sort_values("_value", ascending=False, kind="stable")
        names = [
            quote(section, display(row["종목명"]), row["_change"], "종목", also=(row["종목명"], row.get("영문명", "")), industry=line_of(row["종목명"], row.get("업종")))
            for _, row in table.head(100).iterrows()
        ]
        by_code.update({str(row.get("심볼") or row.get("종목코드") or ""): name for name, (_, row) in zip(names, table.head(100).iterrows()) if name})
        listed.update(frame.attrs.get("listed") or {})
        shown = [n for n in names if n][: other.TOP_COUNT]
        section["leaders"] += shown
        section["top"] = section["leaders"]
        label = {"상해(후강통)": "상해 ", "심천(선강통)": "심천 "}.get(market, "")
        if shown:
            tops.append(f"{label}거래대금 TOP{other.TOP_COUNT}: " + ", ".join(show(n, section) for n in shown))
        flows = frame.attrs.get("flows") or {}
        if flows:
            each = [f"{name} {value:+,.1f}억 대만달러" for name, value in flows.items() if "합계" not in name]
            total = [f"({name} {value:+,.1f}억 대만달러)" for name, value in flows.items() if "합계" in name]
            section["before"].append("• 수급: " + ", ".join(each) + "".join(total))
    for name, change in sectors.items():
        quote(section, f"{name} 업종", change, "업종", also=(name,))
    section["before"] += (sector_lines(sectors) if sectors else []) + (["", *tops] if tops else [])
    if trends is not None:
        shares = {name[4:]: float(count) for name, count in official.items() if name.startswith("주식수:")}
        trends[country] = sector_trend.start(country, date, dict(sectors), listed=lambda: sector_trend.taiwanese(listed, shares, line_of, date), display=display)

    telegram(section, doc)
    told = []
    for story in stories:
        about = []
        for code in story["codes"]:
            if code not in by_code:
                name, change, *given = story["quotes"].get(code) or ("", None)
                if not name and code in listed and story["focus"]:
                    name, close, moved = listed[code][0], number(listed[code][1]), number(listed[code][2])
                    change = 100 * moved / (close - moved) if close and moved is not None and close != moved else None
                shown = display(name) if name else ""
                # without a name our readers can read, it is not written about
                by_code[code] = quote(section, shown, change, "종목", also=(name,), industry=line_of(name, *given)) if shown and not re.search(r"[\u4e00-\u9fff]", shown) else None
            about.append(by_code[code])
        if story["codes"] and not any(about):
            continue  # about a stock whose close is not known: nothing could be written about it
        told.append(story["text"].split(" — ")[0])
        source(section, "R", story["tag"], story["text"], about=about)
    news, local = data.get("news") or {}, ((data.get("news") or {}).get("local") or {}).get(country) or {}
    english = [a for topic in other.COUNTRY_NEWS.get(country, []) for a in (news.get("topics") or {}).get(topic) or []]
    headlines(section, english, other.COUNTRY_PREFERRED_SOURCES.get(country, []), date)
    headlines(section, [a for articles in local.values() for a in articles], LOCAL_SOURCES.get(country, ()), date, told=told)
    movers = (data.get("movers") or {}).get(country) or {}
    for article in movers.get("market") or []:
        if not stock_headlines.repeats(article["title"], told):
            source(section, "M", f"현지 기사 {article['source']}", article["title"] + (f" — {article['summary']}" if article.get("summary") else ""))
    for mover in movers.get("movers") or []:
        name = quote(section, display(mover["name"]), mover["change"], "종목", also=mover.get("names") or ())
        for article in mover.get("articles") or []:
            if stock_headlines.repeats(article["title"], told):
                continue
            stock_story(section, f"종목 기사 {article['source']}", article["title"], article.get("summary") or "", name)
    return section


# ── a whole message
def day_of(region: str, report_date: str | None) -> str:
    return f"{datetime.strptime(telegram_digest.digest_date('us' if region == 'us' else 'kr', report_date), '%Y%m%d'):%Y-%m-%d}"


def _blocks(*blocks: list[str]) -> list[str]:
    """The blocks that could be read, one under another with a line between."""
    found = [block for block in blocks if block]
    return [line for i, block in enumerate(found) for line in ([""] if i else []) + block]


def prepare(region: str, report_date: str | None = None, digests: dict | None = None, closed: set[str] = frozenset(), include_krx: bool = True) -> list[dict]:
    """One entry per message. Data is collected as for the usual review, headlines unjudged. What several
    markets share stands once in the evening, in the first message, and once in the American review."""
    from naver_scraper import fetch_global_indicators

    digests, date = digests or {}, day_of(region, report_date)
    title = f"{datetime.strptime(date, '%Y-%m-%d'):%y.%m.%d}"
    if region == "us":
        data = us.collect(True, None, report_date, judged=False)
        trend = sector_trend.start("미국", date, funds=data.get("etf_funds") or [], display=_short)
        shared = sector_trend.compare(date, {"미국": _short})
        section = us_section(data, digests.get("us"), date)
        return [{"title": f"{title} 미국 마감시황", "date": date, "sections": [{**section, "trend": _blocks(trend(), shared())}]}]
    if region == "korea":
        trend, shared = sector_trend.start("한국", date), sector_trend.compare(date, {"미국": _short})
        section = korea_section(korea.collect(include_krx, True, None, report_date), digests.get("kr"), date)
        return [{"title": f"{title} 한국 마감시황", "date": date, "sections": [{**section, "trend": _blocks(trend(), shared())}]}]
    groups = [[c for c in group if c not in closed] for group in other.REPORT_GROUPS]
    with ThreadPoolExecutor(4) as pool:  # read while the rest is collected
        stories = {c: pool.submit(asia_reasons.fetch, c, date) for group in groups for c in group}
        data = other.collect(True, fetch_global_indicators(), report_date, judged=False)
    trends = {}
    reviews = [
        {"title": f"{title} {'·'.join(countries)} 마감시황", "date": date,
         "sections": [asia_section(c, data, digests.get("kr"), date, stories[c].result(), trends) for c in countries]}
        for countries in filter(None, groups)
    ]
    shared = sector_trend.compare(date, {"미국": _short}) if "한국" in closed and reviews else None  # else it stands in the Korean review
    for i, section in enumerate(section for review in reviews for section in review["sections"]):
        section["trend"] = _blocks(trends[section["country"]]() if section["country"] in trends else [], shared() if shared and not i else [])
    return reviews
