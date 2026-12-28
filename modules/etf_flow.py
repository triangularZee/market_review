"""US ETF flow: the biggest gains and losses, and where trading grew or dried up the most.

The plain turnover ranking does not show this. Leveraged funds, T-bill funds and five copies of
the S&P 500 fill it. So one fund stands for each index, style, sector, theme, country, bond and
commodity, and at most two of a kind enter one list.

Two free sources are read: Naver for the day's change, Yahoo for the volumes behind a 20-day
average. Changes count distributions back in, as Naver shows them: on 2026-12-15 the Korea fund
paid out 11.5% and its price fell 14.5%, though it lost 3.3%. A source can be late to record a
payout, and that can only make a fund look worse, so the better figure is used when they disagree.
Funds whose payouts neither records (UUP, DBA) are left out.

The table is written by code and put into the finished text, so its numbers are never retyped.
"""

from __future__ import annotations

import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import requests

QUOTE_URL = "https://polling.finance.naver.com/api/realtime/worldstock/etf/"
CHART_URLS = (
    "https://query1.finance.yahoo.com/v8/finance/chart/{}",
    "https://query2.finance.yahoo.com/v8/finance/chart/{}",
)
HEADERS = {"User-Agent": "Mozilla/5.0"}

TOP = 5  # funds in each list
PER_GROUP = 2  # of one kind in a list, so that oil, drillers and energy do not fill it
DAYS = 20  # trading days behind the average
LIQUID = 200e6  # dollars a day; below this a single block trade looks like a flow
MIN_FUNDS = 60  # with fewer the ranking would mislead, so there is no table
LATE_PAYOUT = 0.25  # %p between the sources that means one of them missed a payout
SPLIT = 20.0  # %p that means a split one of them missed: leave the fund out

# Naver code: (name, kind). The Yahoo symbol is the part before the dot.
FUNDS = {
    "SPY": ("S&P500", "지수"), "QQQ.O": ("나스닥100", "지수"), "DIA": ("다우", "지수"),
    "IWM": ("소형주", "지수"), "MDY": ("중형주", "지수"), "RSP": ("S&P500 동일가중", "지수"),
    "IWF": ("성장주", "스타일"), "IWD": ("가치주", "스타일"), "MTUM.K": ("모멘텀주", "스타일"),
    "USMV.K": ("저변동성주", "스타일"), "SCHD.K": ("배당주", "스타일"), "MAGS.K": ("빅테크7", "스타일"),
    "ARKK.K": ("혁신성장주", "스타일"),
    "XLK": ("기술", "기술"), "XLC": ("커뮤니케이션", "기술"), "SMH.O": ("반도체", "기술"),
    "DRAM.K": ("메모리", "기술"), "IGV": ("소프트웨어", "기술"), "CIBR.O": ("사이버보안", "기술"),
    "BOTZ.O": ("로봇", "기술"), "BAI": ("AI", "기술"), "QTUM.O": ("양자컴퓨팅", "기술"),
    "FDN": ("인터넷", "기술"), "SKYY.O": ("클라우드", "기술"),
    "XLY": ("경기소비재", "소비"), "XLP": ("필수소비재", "소비"), "XRT": ("소매유통", "소비"),
    "XHB": ("주택건설", "소비"), "JETS.K": ("항공사", "소비"),
    "XLF": ("금융", "금융"), "KRE": ("지역은행", "금융"), "KBWB.O": ("대형은행", "금융"),
    "XLRE.K": ("부동산", "금융"),
    "XLV": ("헬스케어", "헬스케어"), "XBI": ("바이오", "헬스케어"), "IHI": ("의료기기", "헬스케어"),
    "PPH.O": ("제약", "헬스케어"),
    "XLI": ("산업재", "산업"), "ITA": ("방산", "산업"), "IYT": ("운송", "산업"), "PAVE.K": ("인프라", "산업"),
    "GRID.O": ("전력망", "산업"), "UFO.O": ("우주", "산업"), "XLB": ("소재", "산업"),
    "XLU": ("유틸리티", "전력"), "URA": ("우라늄", "전력"), "NLR": ("원전", "전력"), "TAN": ("태양광", "전력"),
    "ICLN.O": ("클린에너지", "전력"), "LIT": ("2차전지", "전력"),
    "XLE": ("에너지", "에너지"), "XOP": ("석유개발", "에너지"), "OIH": ("유전서비스", "에너지"),
    "USO": ("원유", "에너지"), "UNG": ("천연가스", "에너지"),
    "GLD": ("금", "금속"), "SLV": ("은", "금속"), "GDX": ("금광주", "금속"), "COPX.K": ("구리광산주", "금속"),
    "XME": ("금속·광산주", "금속"), "REMX.K": ("희토류", "금속"),
    "TLT.O": ("미 장기국채", "채권"), "IEF.O": ("미 중기국채", "채권"), "SHY.O": ("미 단기국채", "채권"),
    "LQD": ("투자등급 회사채", "채권"), "HYG": ("하이일드채", "채권"), "EMB.O": ("신흥국채", "채권"),
    "TIP": ("물가연동국채", "채권"), "MUB": ("지방채", "채권"),
    "IBIT.O": ("비트코인", "가상자산"),
    "EFA": ("미국 외 선진국", "해외"), "VGK": ("유럽", "해외"), "EWJ": ("일본", "해외"), "EWY": ("한국", "해외"),
    "EWT": ("대만", "해외"), "FXI": ("중국 대형주", "해외"), "KWEB.K": ("중국 인터넷", "해외"),
    "INDA.K": ("인도", "해외"), "EWZ": ("브라질", "해외"), "EEM": ("신흥국", "해외"),
}

TAG = "<etf_flow:US>"
HEADING = "ETF 흐름 (배수는 20일 평균 대비 거래대금)"
LISTS = ("수익률 상위", "수익률 하위", "거래대금 증감 상위", "거래대금 증감 하위")
# The same lists written by the model; ours replace them.
RETYPED = re.compile(rf"^\s*(?:[•\-]\s*)?(?:ETF 흐름 \(배수|(?:{'|'.join(LISTS)})\s*:)")


@dataclass
class Fund:
    code: str
    change: float  # %, distributions counted back in
    value: float | None = None  # dollars traded that day
    average: float | None = None  # dollars a day over the 20 days before

    @property
    def symbol(self) -> str:
        return self.code.split(".")[0]

    @property
    def name(self) -> str:
        return FUNDS[self.code][0]

    @property
    def kind(self) -> str:
        return FUNDS[self.code][1]

    @property
    def times(self) -> float | None:
        return self.value / self.average if self.value and self.average else None


def _quotes(date: str) -> dict[str, tuple[float, float]]:
    """{code: (change %, dollars traded)} from Naver, for that session only."""
    codes, quotes = list(FUNDS), {}
    for start in range(0, len(codes), 30):
        try:
            response = requests.get(QUOTE_URL + ",".join(codes[start : start + 30]), headers=HEADERS, timeout=10)
            response.raise_for_status()
            rows = response.json().get("datas") or []
        except (requests.RequestException, ValueError, AttributeError) as exc:
            print(f"[ETF] 네이버 조회 실패: {type(exc).__name__}")
            continue
        for row in rows:
            try:
                if str(row["localTradedAt"])[:10] == date and row["reutersCode"] in FUNDS:
                    quotes[row["reutersCode"]] = (
                        float(str(row["fluctuationsRatio"]).replace(",", "")),
                        float(str(row["accumulatedTradingValueRaw"]).replace(",", "")),
                    )
            except (KeyError, TypeError, ValueError):
                continue
    return quotes


def read_chart(result: dict, date: str) -> dict:
    """One fund's Yahoo chart: change, value, average, the session before, and an early close."""
    meta, quote = result["meta"], result["indicators"]["quote"][0]
    zone = timezone(timedelta(seconds=meta.get("gmtoffset", -18000)))

    def day(stamp: int) -> str:
        return datetime.fromtimestamp(stamp, zone).date().isoformat()

    last = day(meta["regularMarketTime"])
    rows = {}
    for stamp, close, volume, adjusted in zip(
        result["timestamp"], quote["close"], quote["volume"], result["indicators"]["adjclose"][0]["adjclose"]
    ):
        # The newest bar is sometimes still empty while the quote beside it is complete.
        if day(stamp) == last and not (close and volume and adjusted):
            close = adjusted = meta["regularMarketPrice"]
            volume = meta["regularMarketVolume"]
        if close and volume and adjusted:
            rows[day(stamp)] = (close * volume, adjusted)
    before = [key for key in sorted(rows) if key < date]
    today = rows.get(date)
    regular = (meta.get("currentTradingPeriod") or {}).get("regular") or {}
    return {
        "change": (today[1] / rows[before[-1]][1] - 1) * 100 if today and before else None,
        "value": today[0] if today else None,
        "average": sum(rows[key][0] for key in before[-DAYS:]) / DAYS if len(before) >= DAYS else None,
        "previous": before[-1] if before else None,
        "short": bool(regular) and day(regular["start"]) == date and regular["end"] - regular["start"] < 6 * 3600,
    }


def _chart(code: str, date: str) -> dict | None:
    for url in CHART_URLS:
        try:
            response = requests.get(
                url.format(code.split(".")[0]), headers=HEADERS, timeout=10,
                params={"interval": "1d", "range": "3mo", "events": "div,split"},
            )
            response.raise_for_status()
            return read_chart(response.json()["chart"]["result"][0], date)
        except (requests.RequestException, ValueError, KeyError, IndexError, TypeError):
            continue
    return None


def agreed_change(naver: float | None, yahoo: float | None) -> float | None:
    if naver is None or yahoo is None:
        return yahoo if naver is None else naver
    if abs(naver - yahoo) > SPLIT:
        return None
    return yahoo if yahoo - naver > LATE_PAYOUT else naver


def collect(date: str) -> tuple[list[Fund], bool]:
    """(funds of that session, whether it closed early)"""
    quotes = _quotes(date)
    with ThreadPoolExecutor(8) as pool:
        charts = {code: chart for code, chart in zip(FUNDS, pool.map(lambda c: _chart(c, date), FUNDS)) if chart}
    # A chart that skipped a session would show two days as one.
    sessions = Counter(chart["previous"] for chart in charts.values() if chart["previous"])
    previous = sessions.most_common(1)[0][0] if sessions else None
    funds, late = [], []
    for code in FUNDS:
        chart = charts.get(code) or {}
        naver, traded = quotes.get(code, (None, None))
        yahoo = chart.get("change") if chart.get("previous") == previous else None
        change = agreed_change(naver, yahoo)
        if change is None:
            continue
        if naver is not None and yahoo is not None and abs(naver - yahoo) > LATE_PAYOUT:
            late.append(code)
        funds.append(Fund(code, change, chart.get("value") or traded, chart.get("average")))
    short = any(chart["short"] for chart in charts.values())
    print(
        f"[ETF] {date} {len(funds)}/{len(FUNDS)}개 (네이버 {len(quotes)} · 야후 {len(charts)})"
        + (" · 조기 폐장" if short else "")
        + (f" · 배당 반영이 달라 높은 쪽 사용: {', '.join(late)}" if late else "")
    )
    return funds, short


def ranked(funds: list[Fund], key, highest: bool) -> list[Fund]:
    picked, used = [], Counter()
    for fund in sorted(funds, key=key, reverse=highest):
        if used[fund.kind] < PER_GROUP:
            used[fund.kind] += 1
            picked.append(fund)
        if len(picked) == TOP:
            break
    return picked


LEAD = 3  # of each list, for the stock review
NO_STOCKS = {"USO", "UNG", "GLD", "SLV"}  # and every bond fund: there is no stock to write about


def leading(funds: list[Fund]) -> list[tuple[Fund, list[str]]]:
    """The funds the stock review is built around: top and bottom three by return, then by dollars
    traded against their own average. A fund on two lists comes once, with both reasons."""
    pool = [f for f in funds if f.kind != "채권" and f.code not in NO_STOCKS]
    traded = [f for f in pool if f.times is not None and f.average >= LIQUID]
    found: dict[str, tuple[Fund, list[str]]] = {}
    for label, group, key, highest in (
        ("수익률 상위", pool, lambda f: f.change, True), ("수익률 하위", pool, lambda f: f.change, False),
        ("거래대금 증감 상위", traded, lambda f: f.times, True), ("거래대금 증감 하위", traded, lambda f: f.times, False),
    ):
        for fund in ranked(group, key, highest)[:LEAD]:
            found.setdefault(fund.code, (fund, []))[1].append(label)
    return list(found.values())


def _percent(change: float) -> str:
    return f"{change:+.2f}%" if round(change, 2) else "0.00%"


def table(funds: list[Fund], short: bool = False) -> str:
    """The lines as they appear in the review; '' when too little was read."""
    if len(funds) < MIN_FUNDS:
        return ""
    traded = [fund for fund in funds if fund.times is not None]
    liquid = [fund for fund in traded if fund.average >= LIQUID]
    summary = f"• 전체: 상승 {sum(f.change > 0 for f in funds)} · 하락 {sum(f.change < 0 for f in funds)}"
    enough = len(traded) >= MIN_FUNDS  # volumes read for part of the list would rank only that part
    if enough:
        total = sum(f.value for f in traded) / sum(f.average for f in traded)
        summary += f", 거래대금 {total:.1f}배"
    lines = [HEADING, summary + ("(조기 폐장)" if short else "")]

    def by_change(fund: Fund) -> str:
        return f"{fund.name} {fund.symbol}({_percent(fund.change)}" + (f", {fund.times:.1f}배)" if fund.times else ")")

    def by_value(fund: Fund) -> str:
        return f"{fund.name} {fund.symbol}({fund.times:.1f}배, {_percent(fund.change)})"

    shown = [(funds, lambda f: f.change, by_change)]
    if enough and len(liquid) >= 4 * TOP:
        shown.append((liquid, lambda f: f.times, by_value))
    for (pool, key, write), (top, bottom) in zip(shown, (LISTS[:2], LISTS[2:])):
        for label, highest in ((top, True), (bottom, False)):
            lines.append(f"• {label}: " + ", ".join(write(fund) for fund in ranked(pool, key, highest)))
    return "\n".join(lines)


def build(date: str, keep: list | None = None) -> str:
    """The table for a session, or '' - the review goes out either way. keep receives the funds."""
    try:
        funds, short = collect(date)
        if keep is not None:
            keep.extend(funds)
        return table(funds, short)
    except Exception as exc:  # noqa: BLE001
        print(f"[ETF] 건너뜀: {type(exc).__name__}: {exc}")
        return ""


def insert(report: str, context: str) -> str:
    """Put the table that the model was shown above the US Daily Review."""
    shown = re.search(rf"(?ms)^{re.escape(TAG)}\n(.*?)(?=^\s*<|^\s*\[|\Z)", context)
    if not shown or not shown[1].strip():
        return report
    lines = [line for line in report.splitlines() if not RETYPED.match(line)]
    start = next((i for i, line in enumerate(lines) if line.strip() == "[미국]"), 0)
    at = next((i for i in range(start, len(lines)) if re.match(r"\W*Daily Review", lines[i])), None)
    if at is None:
        return "\n".join(lines).rstrip() + "\n\n" + shown[1].strip()
    return "\n".join([*lines[:at], shown[1].strip(), "", *lines[at:]])
