"""Won-dollar rate at the 15:30 Seoul close.

The rate Naver shows is a bank's posted rate. It keeps moving into the evening and is
compared with the previous evening, so its direction can be the opposite of the market
close (2026-12-23: posted +0.07%, close 0.4 won lower). News agencies run the close every
day in one fixed headline: "[외환] 원/달러 환율 0.4원 내린 1,338.9원(15:30 기준가)".
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from datetime import datetime
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

import pandas as pd
import requests

KST = ZoneInfo("Asia/Seoul")
URL = "https://news.google.com/rss/search"
QUERY = '"[외환]" 원/달러 환율 15:30 기준가 when:7d'
HEADLINE = re.compile(
    r"(?:원\s?[/·]\s?달러|달러\s?[-/·]\s?원)\s*환율\s*([\d,.]+)원\s*(내린|오른)\s*([\d,]+\.\d+)원\s*\(15:30\s*기준가\)"
)
UNKNOWN = "미국 USD(은행 고시, 마감가 아님)"


def parse(titles: list[tuple[datetime, str]], date: str) -> tuple[float, float] | None:
    """(rate, change) for the day, or None unless every headline of that day agrees.

    Google sometimes stamps an old story with today's time, so a figure that was already
    reported on an earlier day is not today's."""
    today, earlier = set(), set()
    for at, title in titles:
        found = HEADLINE.search(title)
        if not found:
            continue
        at = at.astimezone(KST)
        move = float(found[1].replace(",", "")) * (1 if found[2] == "오른" else -1)
        figure = (float(found[3].replace(",", "")), move)
        if f"{at:%Y-%m-%d}" == date and f"{at:%H:%M}" >= "15:30":
            today.add(figure)
        elif f"{at:%Y-%m-%d}" < date:
            earlier.add(figure)
    today -= earlier
    return today.pop() if len(today) == 1 else None


def seoul_close(date: str) -> tuple[float, float] | None:
    try:
        response = requests.get(
            URL, params={"q": QUERY, "hl": "ko", "gl": "KR", "ceid": "KR:ko"},
            headers={"User-Agent": "Mozilla/5.0"}, timeout=10,
        )
        response.raise_for_status()
        items = ET.fromstring(response.content).iter("item")
        titles = [(parsedate_to_datetime(i.findtext("pubDate")), i.findtext("title") or "") for i in items]
        return parse(titles, date)
    except Exception as exc:  # noqa: BLE001 - the review goes out either way
        print(f"[환율] 15:30 기준가 조회 실패: {type(exc).__name__}")
        return None


def use_seoul_close(indicators: pd.DataFrame, date: str) -> pd.DataFrame:
    """Indicators with the dollar row at the 15:30 close. If it cannot be confirmed the
    posted rate stays, named as such and without a change, so no direction is claimed."""
    if not isinstance(indicators, pd.DataFrame) or indicators.empty or "종목명" not in indicators:
        return indicators
    dollar = indicators["종목명"].astype(str).str.strip().eq("미국 USD")
    if not dollar.any():
        return indicators
    table = indicators.copy()
    for column in ("현재가", "전일대비", "등락률(%)"):
        if column in table:
            table[column] = table[column].astype(object)
    posted = pd.to_numeric(str(table.loc[dollar, "현재가"].iloc[0]).replace(",", ""), errors="coerce")
    close = seoul_close(date)
    if close and pd.notna(posted) and abs(close[0] / posted - 1) > 0.02:
        close = None
    if close:
        rate, move = close
        values = {
            "현재가": f"{rate:,.2f}",
            "전일대비": f"{'▲' if move > 0 else '▼' if move < 0 else '-'} {abs(move):.2f}",
            "등락률(%)": f"{move / (rate - move) * 100:+.2f}",
        }
        print(f"[환율] 15:30 기준가 {rate:,.1f}원 ({move:+.1f}원)")
    else:
        values = {"종목명": UNKNOWN, "전일대비": "-", "등락률(%)": "-"}
        print("[환율] 15:30 기준가를 확인하지 못해 등락률 없이 고시환율만 사용")
    for column, value in values.items():
        if column in table:
            table.loc[dollar, column] = value
    return table
