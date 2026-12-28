"""Read the daily Telegram digest that sector_weekly writes (daily_digest.py).

One-way hand-off: this side only reads. A digest that is missing, broken, stale or
for another day is ignored, and the review goes out exactly as it would without it.
The writer deletes files after 7 days.
"""

from __future__ import annotations

import functools
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

KST = ZoneInfo("Asia/Seoul")
DEFAULT_DIR = "/srv/market_digest/outbox"
PRICE_URL = "https://polling.finance.naver.com/api/realtime/domestic/stock/"
CHART_URL = "https://api.stock.naver.com/chart/domestic/item/{}/minute"
SEGMENT = {"overnight": "개장 전", "intraday": "장중", "after_close": "마감 후"}
KIND = {"opinion": "의견", "report": "증권사 의견", "recap": "마감 정리"}
BOILERPLATE = re.compile(r"\*?\s*(?:본 리서치|본 자료|본 조사|당사는|무단|저작권|Compliance|Disclaimer).*$", re.S | re.I)
# Does the text itself say a price moved? If not, linking it to one is our guess.
PRICE_MOVE = re.compile(
    r"주가|특징주|상한가|하한가|신고가|신저가"
    r"|(?:[가-힣A-Z]주|증시|지수|코스피|코스닥|종목)(?:가|는|은|이|도)?\s[^.•]{0,20}(?:강세(?!론)|약세|급등|급락|상승|하락|반등)(?!의| ?(?:전망|가능|기대))"
)
# When the regular session ends; 16:30 on the day of the college entrance exam. While the after-hours
# market is open (15:40-20:00) the quote gives that market's end instead, and reviews written at
# 18:10 took the price of that minute for the close (12/22-12/28).
REGULAR_END = {"1530", "1630"}
# A filing is shown when its stock moved this much (%); big ones (earnings, 10%+ of sales) need less.
FILING_MOVE, FILING_MOVE_BIG = 3.0, 1.0
FILINGS_MAX, FILINGS_LATER_MAX = 8, 4
NOT_REVIEW = re.compile(r"주목\s?할\s?이벤트|일정|캘린더")


def _never_breaks_the_review(fallback):
    """The digest is a bonus: whatever is wrong with it, return the fallback and carry on."""

    def wrap(function):
        @functools.wraps(function)
        def guarded(*args, **kwargs):
            try:
                return function(*args, **kwargs)
            except Exception as exc:  # noqa: BLE001
                print(f"[digest] {function.__name__} 건너뜀: {type(exc).__name__}: {exc}")
                return fallback(*args) if callable(fallback) else fallback

        return guarded

    return wrap


def digest_date(market: str, report_date: str | None = None) -> str:
    """Trading day as YYYYMMDD. The US review runs the next morning in Korea."""
    if report_date:
        for fmt in ("%Y-%m-%d", "%Y%m%d", "%y.%m.%d"):
            try:
                return datetime.strptime(report_date.strip(), fmt).strftime("%Y%m%d")
            except ValueError:
                continue
    return datetime.now(ZoneInfo("America/New_York") if market == "us" else KST).strftime("%Y%m%d")


def _variant(market: str) -> str:
    """DIGEST_VARIANT=ai reads digest_us_ai_<date>.json, the US digest whose posts a model picked."""
    return os.environ.get("DIGEST_VARIANT", "").strip() if market == "us" else ""


def _read(market: str, date: str, variant: str = "") -> tuple[dict | None, str]:
    name = f"digest_{market}_{variant}_{date}.json" if variant else f"digest_{market}_{date}.json"
    path = Path(os.environ.get("DIGEST_DIR") or DEFAULT_DIR) / name
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None, "파일 없음"
    except (OSError, ValueError) as exc:
        return None, f"읽기 실패 {type(exc).__name__}"
    if not isinstance(doc, dict) or doc.get("schema") != 1:
        return None, "형식이 다름"
    if doc.get("market") != market or doc.get("trade_date") != date:
        return None, "다른 날짜·시장"
    if doc.get("status") not in {"ok", "partial"}:
        return None, f"상태 {doc.get('status')}"
    if not isinstance(doc.get("items"), list) or not doc["items"]:
        return None, "항목 없음"
    return doc, "ok"


@_never_breaks_the_review(None)
def load(market: str, report_date: str | None = None, wait_until: str | None = None) -> dict | None:
    """The digest, or None. wait_until is HH:MM KST; only a file that is not there yet is waited for."""
    if os.environ.get("DIGEST", "on").strip().lower() in {"off", "0", "false"}:
        return None
    date = digest_date(market, report_date)
    deadline = None
    if wait_until:
        hour, minute = map(int, wait_until.split(":"))
        deadline = datetime.now(KST).replace(hour=hour, minute=minute, second=0, microsecond=0)
    # The usual digest stands in for a variant that did not arrive in time.
    for variant in dict.fromkeys((_variant(market), "")):
        while True:
            doc, reason = _read(market, date, variant)
            if doc or reason != "파일 없음" or deadline is None or datetime.now(KST) >= deadline:
                break
            time.sleep(5)
        if doc:
            break
        if variant:
            print(f"[digest] {market} {date} {variant}: 사용 안 함 ({reason}), 평소 요약으로 대신함")
    named = (("china", "중국"), ("taiwan", "대만"), ("filings", "공시"))
    extra = "".join(f" · {n} {len(doc[k])}건" for k, n in named if doc and doc.get(k))
    label = f"{market} {date}" + (f" {variant}" if doc and variant else "")
    print(f"[digest] {label}: " + (f"{doc['status']} {len(doc['items'])}건{extra}" if doc else f"사용 안 함 ({reason})"))
    return doc


def _official_close(code: str, date: str, end: str) -> float | None:
    """Last regular-session price. The quote itself keeps moving in after-hours trading,
    which starts ten minutes after the close."""
    until = datetime.strptime(date + end, "%Y%m%d%H%M") + timedelta(minutes=9)
    try:
        response = requests.get(
            CHART_URL.format(code), headers={"User-Agent": "Mozilla/5.0"}, timeout=10,
            params={"startDateTime": f"{date}0900", "endDateTime": f"{until:%Y%m%d%H%M}"},
        )
        response.raise_for_status()
        prices = [
            (str(row["localDateTime"]), float(row["currentPrice"]))
            for row in response.json()
            if f"{date}0900" <= str(row["localDateTime"])[:12] <= f"{until:%Y%m%d%H%M}"
        ]
    except (requests.RequestException, ValueError, KeyError, TypeError):
        return None
    return max(prices)[1] if prices else None


def fetch_changes(codes: list[str], date: str) -> dict[str, str]:
    """{code: '+1.23%'} at the regular close of the given day only. A stock whose close
    cannot be read is left out: no number is better than an after-hours one."""
    codes = sorted({c for c in codes if re.fullmatch(r"[0-9A-Z]{6}", c)})
    previous: dict[str, tuple[float, str]] = {}
    for start in range(0, len(codes), 30):
        try:
            response = requests.get(
                PRICE_URL + ",".join(codes[start : start + 30]),
                headers={"User-Agent": "Mozilla/5.0"}, timeout=10,
            )
            response.raise_for_status()
            rows = response.json().get("datas") or []
        except (requests.RequestException, ValueError, AttributeError) as exc:
            print(f"[digest] 등락률 조회 실패: {type(exc).__name__}")
            continue
        for row in rows:
            traded = str(row.get("localTradedAt", ""))[:10].replace("-", "")
            try:
                now, moved = (
                    float(str(row.get(key, "")).replace(",", ""))
                    for key in ("closePrice", "compareToPreviousClosePrice")
                )
            except ValueError:
                continue
            end = str((row.get("stockExchangeType") or {}).get("endTime") or "")
            if traded == date and now - moved > 0:
                previous[str(row.get("itemCode"))] = (
                    now - moved, end if end in REGULAR_END else "1530"
                )
    with ThreadPoolExecutor(6) as pool:
        closes = dict(zip(previous, pool.map(lambda c: _official_close(c, date, previous[c][1]), previous)))
    missing = [code for code, close in closes.items() if close is None]
    if missing:
        print(f"[digest] 종가를 못 읽어 등락률 생략: {', '.join(missing)}")
    return {
        code: f"{(close / previous[code][0] - 1) * 100 + 0.0:+.2f}%"
        for code, close in closes.items() if close is not None
    }


def recap_part(text: str, country: str) -> str:
    """One broker closing note covers Korea and China under '# …' headings; return one side."""
    text = BOILERPLATE.sub("", text).strip()
    parts = [p.strip() for p in re.split(r"(?:^|\s)#\s+", text) if p.strip()]
    if len(parts) < 2:
        return text if country == "한국" else ""
    china = [p for p in parts if re.match(r"(?:중국|홍콩|중화권)", p)]
    if country == "중국":
        return " ".join(china)
    return " ".join(p for p in parts if p not in china and not NOT_REVIEW.match(p))


def _official_numbers(text: str, item: dict, changes: dict[str, str]) -> str:
    """The note goes out before the closing auction settles, so its changes for Korean stocks
    are replaced by the 15:30 close; one that cannot be read is left out."""
    for name, code in (item.get("priced") or {}).items():
        text = re.sub(
            rf"(?<![가-힣A-Za-z0-9]){re.escape(name)}\([+-]?\d+(?:\.\d+)?%\)",
            lambda _, n=name, c=changes.get(code): f"{n}({c})" if c else n, text,
        )
    return text


def _one_topic_per_line(text: str) -> str:
    """The note arrives on one line; split it so a reason stays next to its own stocks."""
    return re.sub(r"\s+(?:▶️?\s*|(?=·\s))", "\n  ", text)


def _grades() -> set[str]:
    return {g.strip().upper() for g in os.environ.get("DIGEST_GRADES", "A,B").split(",")}


def _line(item: dict, changes: dict[str, str], text: str) -> str:
    kind = item.get("kind", "event")
    market_note = item.get("scope") == "market"  # says how that market itself moved
    cause = "원인 후보" if item.get("usable_as_cause") else "원인 아님"
    if cause == "원인 후보" and item.get("grade") != "A" and not market_note and not PRICE_MOVE.search(text):
        cause = "주가 언급 없는 소식"
    # A stock that hardly moved has nothing to explain, however solid the news is.
    moves = [abs(float(changes[t["code"]].rstrip("%"))) for t in item.get("tickers", []) if t.get("code") in changes]
    if cause != "원인 아님" and moves and max(moves) < FILING_MOVE_BIG:
        cause = "원인 아님"
    at = f" {str(item.get('first_seen', ''))[11:16]}" if market_note else ""
    label = f"{item.get('grade', 'B')}·{SEGMENT.get(item.get('segment'), '')}{at}·" + (
        KIND[kind] if kind in KIND else cause
    )
    names = [
        f"{t['name']}({changes[t['code']]})" for t in item.get("tickers", []) if t.get("code") in changes
    ]
    return f"- [{label}] " + (f"{', '.join(names)}: " if names and kind != "recap" else "") + text


def _filing_lines(doc: dict, changes: dict[str, str]) -> list[str]:
    """What companies filed themselves. A filing explains today only if it came out before the
    close and the stock really moved; one after the close is news for tomorrow."""
    moved, later = [], []
    for item in doc.get("filings") or []:
        code, text = item.get("code"), str(item.get("text", "")).strip()
        at = datetime.fromisoformat(item["filed_at"])
        if not text:
            continue
        if item.get("segment") == "after_close":
            if item.get("big"):
                later.append(f"- [공시·마감 후 {at:%H:%M}·원인 아님] {item['name']}: {text}")
        elif code in changes:
            size = abs(float(changes[code].rstrip("%")))
            if size >= FILING_MOVE or item.get("big") and size >= FILING_MOVE_BIG:
                when = "장중" if item.get("segment") == "intraday" else "개장 전"
                if f"{at:%Y%m%d}" != doc["trade_date"]:
                    when = "직전 거래일 마감 뒤"
                moved.append((size, f"- [공시·{when} {at:%H:%M}·원인 후보] {item['name']}({changes[code]}): {text}"))
    moved.sort(key=lambda pair: -pair[0])
    return [line for _, line in moved[:FILINGS_MAX]] + later[:FILINGS_LATER_MAX]


@_never_breaks_the_review("")
def block(doc: dict | None, country: str, changes: dict[str, str] | None = None) -> str:
    """Prompt section for 한국, 중국 or 미국; empty when there is nothing to add."""
    if not doc:
        return ""
    lines = []
    for item in doc["items"]:
        text = str(item.get("text_internal", "")).strip()
        recap = item.get("kind") == "recap"
        if not text or item.get("grade") not in _grades():
            continue
        if recap and country == "대만":
            continue  # the closing note covers Korea and China only
        if recap and country != "미국":
            text = recap_part(text, country)
            if country == "한국" and changes:
                text = _official_numbers(text, item, changes)
        elif country in {"중국", "대만"}:
            continue  # the general list is about Korea; these two have their own below
        if recap:
            text = _one_topic_per_line(BOILERPLATE.sub("", text).strip())
        if text:
            lines.append(_line(item, changes or {}, text))
    # Picked for that market alone (Chinese desks, Taiwan session notes); older files lack them.
    for item in doc.get({"중국": "china", "대만": "taiwan"}.get(country, ""), []):
        text = str(item.get("text_internal", "")).strip()
        if text and item.get("grade") in _grades():
            lines.append(_line(item, {}, text))
    if country == "한국":
        lines += _never_breaks_the_review([])(_filing_lines)(doc, changes or {})
    return f"\n<telegram:{country}>\n" + "\n".join(lines) if lines else ""


@_never_breaks_the_review("")
def korea_block(doc: dict | None) -> str:
    if not doc:
        return ""
    codes = [t.get("code", "") for item in doc["items"] for t in item.get("tickers", [])]
    codes += [c for item in doc["items"] for c in (item.get("priced") or {}).values()]
    codes += [str(f.get("code", "")) for f in doc.get("filings") or [] if isinstance(f, dict)]
    return block(doc, "한국", fetch_changes(codes, doc["trade_date"]))


@_never_breaks_the_review(lambda report, *_: report)
def drop_copied_lines(report: str, docs: list[dict | None], run: int = 12) -> str:
    """Remove a bullet that repeats 12 or more consecutive source words (the notes forbid redistribution)."""

    def words(text: str) -> list[str]:
        return re.findall(r"[^\s·,.()\[\]]+", text)

    seen = set()
    for doc in filter(None, docs):
        for item in [*doc["items"], *doc.get("china", []), *doc.get("taiwan", [])]:
            tokens = words(str(item.get("text_internal", "")))
            seen.update(tuple(tokens[i : i + run]) for i in range(len(tokens) - run + 1))
    if not seen:
        return report
    kept = []
    for line in report.splitlines():
        tokens = words(line)
        if line.lstrip().startswith(("•", "-")) and any(
            tuple(tokens[i : i + run]) in seen for i in range(len(tokens) - run + 1)
        ):
            print(f"[digest] 원문과 겹쳐 뺀 줄: {line[:60]}…")
            continue
        kept.append(line)
    return "\n".join(kept)
