"""Did each market trade today? A closed market is left out instead of being reported
with the previous session's numbers under today's date."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from zoneinfo import ZoneInfo

import requests

INDEX_URL = {
    "한국": "https://polling.finance.naver.com/api/realtime/domestic/index/KOSPI",
    "중국": "https://api.stock.naver.com/index/.SSEC/basic",
    "홍콩": "https://api.stock.naver.com/index/.HSI/basic",
    "일본": "https://api.stock.naver.com/index/.N225/basic",
    "대만": "https://api.stock.naver.com/index/.TWII/basic",
    "미국": "https://api.stock.naver.com/index/.INX/basic",
}


def _today(country: str) -> str:
    """The session a review sent now is about; the US review goes out the next morning in Korea."""
    zone = "America/New_York" if country == "미국" else "Asia/Seoul"
    return datetime.now(ZoneInfo(zone)).strftime("%Y-%m-%d")


def last_traded(country: str) -> str:
    """Local date of the index's last trade, '' when it cannot be read."""
    for _ in range(2):
        try:
            response = requests.get(INDEX_URL[country], headers={"User-Agent": "Mozilla/5.0"}, timeout=10)
            response.raise_for_status()
            data = response.json()
            row = data["datas"][0] if "datas" in data else data
            return str(row.get("localTradedAt") or "")[:10]
        except (requests.RequestException, ValueError, KeyError, IndexError, TypeError, AttributeError):
            continue
    return ""


def closed_countries(countries: list[str]) -> set[str]:
    """Countries whose index did not trade today. Unknown counts as open, so an outage never
    silences a review."""
    with ThreadPoolExecutor(6) as pool:
        dates = dict(zip(countries, pool.map(last_traded, countries)))
    closed = {c for c, date in dates.items() if date and date < _today(c)}
    for country, date in dates.items():
        if not date:
            print(f"[휴장 확인] {country}: 확인 실패, 장이 열린 것으로 봄")
        elif country in closed:
            print(f"[휴장 확인] {country}: 휴장 (마지막 거래 {date})")
    return closed
