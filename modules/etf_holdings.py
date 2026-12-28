"""What the day's leading ETFs hold: the ten largest positions with their weights, from Yahoo.

The list changes slowly, so each one read is kept in logs/ and stands in when Yahoo does not answer.
"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

import requests

HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
HOLDINGS = "https://query1.finance.yahoo.com/v10/finance/quoteSummary/{}"
KEPT = Path(__file__).resolve().parent.parent / "logs" / "etf_holdings.json"
FRESH_DAYS = 7


def _session() -> tuple[requests.Session, str]:
    session = requests.Session()
    session.headers.update(HEADERS)
    try:
        session.get("https://fc.yahoo.com", timeout=8)  # only sets the cookie the next call needs
    except requests.RequestException:
        pass
    return session, session.get("https://query1.finance.yahoo.com/v1/test/getcrumb", timeout=8).text


def _read(session: requests.Session, crumb: str, symbol: str) -> list[list]:
    try:
        response = session.get(HOLDINGS.format(symbol), params={"modules": "topHoldings", "crumb": crumb}, timeout=10)
        response.raise_for_status()
        rows = response.json()["quoteSummary"]["result"][0]["topHoldings"]["holdings"]
        return [[row["symbol"], round(row["holdingPercent"]["raw"] * 100, 2)] for row in rows if row.get("symbol")]
    except (requests.RequestException, ValueError, KeyError, IndexError, TypeError):
        return []


def fetch(symbols: list[str]) -> dict[str, list[list]]:
    """{'IGV': [['MSFT', 8.6], ...]}. A fund that holds no stocks, or cannot be read, is left out."""
    try:
        kept = json.loads(KEPT.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        kept = {}
    today = date.today()
    old = [s for s in symbols if s not in kept or (today - date.fromisoformat(kept[s]["read"])).days >= FRESH_DAYS]
    if old:
        try:
            session, crumb = _session()
            with ThreadPoolExecutor(4) as pool:
                for symbol, rows in zip(old, pool.map(lambda s: _read(session, crumb, s), old)):
                    if rows:
                        kept[symbol] = {"read": today.isoformat(), "rows": rows}
            KEPT.parent.mkdir(exist_ok=True)
            KEPT.write_text(json.dumps(kept), encoding="utf-8")
        except (requests.RequestException, OSError) as exc:
            print(f"[ETF] 구성 종목 조회 실패, 지난 자료 사용: {type(exc).__name__}")
    found = {s: kept[s]["rows"] for s in symbols if s in kept}
    print(f"[ETF] 구성 종목 {len(found)}/{len(symbols)}개")
    return found
