"""Compare what a US review says about a stock with the stock's quote (main.py --check-quotes).

"The number is somewhere in the material" is not enough: a post written during the session
carries that hour's change. So every percentage beside a stock must agree with a quote.

  same                                   keep
  same stock, another number             write the quote
  same stock, the other direction        take the sentence out: its reason explains a move that did not happen
  not sure which stock, or no quote      take the number out

An index has no stock quote. It is compared with its own chart, or else with a closing note.
"""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher

import requests

HEADERS = {"User-Agent": "Mozilla/5.0"}
SEARCH = "https://ac.stock.naver.com/ac"
PRICE = "https://api.stock.naver.com/stock/{}/price"
CHART = "https://query1.finance.yahoo.com/v8/finance/chart/{}"
INDICES = {"필라델피아반도체": "^SOX", "러셀2000": "^RUT", "s&p500": "^GSPC", "나스닥100": "^NDX", "나스닥": "^IXIC", "다우": "^DJI", "vix": "^VIX"}
SAME, CLOSE = 0.1, 0.3
NAMED = re.compile(r"([가-힣A-Za-z0-9&][가-힣A-Za-z0-9&.\-' ]*?(?:\([^()+\-%]*\))?)\(([+-]?\d+\.\d+)%")
SENTENCE = re.compile(r"(?<=[가-힣)])\.\s+")


def _plain(name: str) -> str:
    return re.sub(r"[\s·.\-']", "", name).lower()


def _get(url: str, **params):
    response = requests.get(url, params=params, headers=HEADERS, timeout=8)
    response.raise_for_status()
    return response.json()


class Quotes:
    """Changes of one session, looked up once per name."""

    def __init__(self, date: str):
        self.date = f"{date[:4]}-{date[4:6]}-{date[6:]}"  # YYYYMMDD
        self._seen: dict[str, tuple[str, float, bool] | None] = {}

    def _change(self, code: str) -> float | None:
        for row in _get(PRICE.format(code), page=1, pageSize=10):
            if str(row.get("localTradedAt", ""))[:10] == self.date:
                return float(row["fluctuationsRatio"])
        return None

    def stock(self, name: str) -> tuple[str, float, bool] | None:
        """(listed name, change, sure it is this stock); None when nothing US-listed answers."""
        if name not in self._seen:
            found = None
            try:
                for item in _get(SEARCH, q=name, target="stock").get("items", []):
                    if item.get("nationCode") != "USA":
                        continue
                    change = self._change(item["reutersCode"])
                    if change is not None:
                        wanted, listed = _plain(name), _plain(item["name"])
                        sure = wanted in {listed, _plain(item["code"])} or (
                            len(wanted) >= 3 and SequenceMatcher(None, wanted, listed).ratio() >= 0.8
                        )
                        found = (item["name"], change, sure)
                    break
            except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError):
                found = None
            self._seen[name] = found
        return self._seen[name]

    def index(self, name: str) -> float | None:
        symbol = next((s for key, s in INDICES.items() if _plain(name).startswith(key)), None)
        if not symbol:
            return None
        if symbol not in self._seen:
            change = None
            try:
                chart = _get(CHART.format(symbol), range="1mo", interval="1d")["chart"]["result"][0]
                offset = chart["meta"].get("gmtoffset", -18000)
                closes = {}
                for stamp, close in zip(chart["timestamp"], chart["indicators"]["quote"][0]["close"]):
                    if close:
                        closes[f"{_day(stamp + offset)}"] = close
                before = [day for day in sorted(closes) if day < self.date]
                if self.date in closes and before:
                    change = (closes[self.date] / closes[before[-1]] - 1) * 100
            except (requests.RequestException, ValueError, KeyError, IndexError, TypeError):
                change = None
            self._seen[symbol] = change
        return self._seen[symbol]


def _day(stamp: int) -> str:
    from datetime import datetime, timezone

    return datetime.fromtimestamp(stamp, timezone.utc).strftime("%Y-%m-%d")


def _names(before: str) -> list[str]:
    """'반면 화이트파이버' -> ['반면 화이트파이버', '화이트파이버']: the longest first, three words at most."""
    words = before.split()
    return [" ".join(words[-count:]) for count in range(min(3, len(words)), 0, -1)]


def _in_table(names: list[str], value: str, table: str) -> bool:
    number = re.escape(value.lstrip("+"))
    for name in names:
        if re.search(re.escape(name) + r"[^\n]{0,70}?" + number, table):
            return True
        theme = re.sub(r"\s*ETF$", "", name)  # "비트코인 ETF" is "비트코인 IBIT" in the table
        if theme != name and theme and re.search(re.escape(theme.split()[-1]) + r"[가-힣 ]*[A-Z]{2,5}\s*\(?" + re.escape(value), table):
            return True
    return False


def drop_reversed(doc: dict | None, date: str, quotes: Quotes | None = None) -> dict | None:
    """Leave out a post that explains a move the close did not keep."""
    if not doc or not any(item.get("moves") for item in doc.get("items", [])):
        return doc
    quotes, kept = quotes or Quotes(date), []
    for item in doc["items"]:
        wrong, right = [], 0
        for move in item.get("moves") or []:
            found = next((q for q in (quotes.stock(n) for n in (move["ticker"], move["name"]) if n) if q and q[2]), None)
            if not found:
                continue
            if abs(found[1]) >= SAME and (found[1] > 0) != (move["dir"] == "up"):
                wrong.append(f"{move['name']} {'상승' if move['dir'] == 'up' else '하락'}이라 했으나 {found[1]:+.2f}%")
            else:
                right += 1
        if wrong or (item.get("moves") and not right):
            print(f"[대조] 이유 글 제외: {', '.join(wrong) or '종목 시세를 확인하지 못함'} | {str(item.get('text_internal', ''))[:50]}")
            continue
        kept.append(item)
    return {**doc, "items": kept}


def check(report: str, context: str, date: str, quotes: Quotes | None = None) -> str:
    """The review with every stock percentage agreeing with a quote. A failure here never stops a review."""
    try:
        return _check(report, context, quotes or Quotes(date))
    except Exception as exc:  # noqa: BLE001
        print(f"[대조] 건너뜀: {type(exc).__name__}: {exc}")
        return report


def _check(report: str, context: str, quotes: Quotes) -> str:
    table, _, notes = context.partition("\n<telegram:")
    closing = "\n".join(line for line in notes.splitlines() if "마감 정리]" in line or line.startswith("·"))
    # Sentence by sentence from the start: where a name begins depends on what stands before it.
    split = []
    for line in report.splitlines():
        lead = re.match(r"\s*(?:[•\-]\s*)?", line)[0]
        split.append((line, lead, SENTENCE.split(line[len(lead):])))
    todo = {}
    for match in (m for _, _, sentences in split for sentence in sentences for m in NAMED.finditer(sentence)):
        names = _names(match[1])
        if not _in_table(names, match[2], table):
            todo[(match[1], match[2])] = names
    with ThreadPoolExecutor(6) as pool:  # fill the cache side by side
        list(pool.map(lambda names: [quotes.stock(name) for name in names], todo.values()))

    counts = {"같음": 0, "시세로 바꿈": 0, "문장 뺌": 0, "숫자 뺌": 0}
    verdicts = {}
    for (before, value), names in todo.items():
        said = float(value)
        index = next((c for c in (quotes.index(name) for name in names) if c is not None), None)
        found = [q for q in (quotes.stock(name) for name in names) if q and (q[2] or abs(q[1] - said) <= CLOSE)]
        if index is not None:
            verdict = ("same",) if abs(index - said) <= SAME else ("write", index)
        elif found:
            actual = found[0][1]
            if abs(actual - said) <= SAME:
                verdict = ("same",)
            elif actual * said < 0 and abs(actual) >= SAME:
                verdict = ("drop", actual)
            else:
                verdict = ("write", actual)
        elif re.search(r"지수$", names[-1]) and value.lstrip("+") in closing:
            verdict = ("same",)
        else:
            verdict = ("unknown",)
        verdicts[(before, value)] = verdict
        if verdict[0] == "same":
            counts["같음"] += 1
        else:
            print(f"[대조] {names[-1]}({value}%): " + {
                "write": lambda: f"시세 {verdict[1]:+.2f}% 로 바꿈", "drop": lambda: f"시세 {verdict[1]:+.2f}%, 방향이 반대라 문장을 뺌",
                "unknown": lambda: "시세를 확인하지 못해 숫자를 뺌"}[verdict[0]]())

    lines = []
    for line, lead, parts in split:
        sentences = []
        for sentence in parts:
            found = [verdicts.get((m[1], m[2]), ("same",)) for m in NAMED.finditer(sentence)]
            if any(v[0] == "drop" for v in found):
                counts["문장 뺌"] += 1
                continue

            def fix(match):
                verdict = verdicts.get((match[1], match[2]), ("same",))
                whole = match[0]
                if verdict[0] == "write":
                    counts["시세로 바꿈"] += 1
                    return whole[: -len(match[2]) - 1] + f"{verdict[1]:+.2f}%"
                if verdict[0] == "unknown":
                    counts["숫자 뺌"] += 1
                    return whole[: -len(match[2]) - 2] + "\x00"
                return whole

            fixed = NAMED.sub(fix, sentence)
            sentences.append(re.sub(r"\x00[^()]*\)", "", fixed))
        if sentences or not line[len(lead):]:
            lines.append(lead + ". ".join(sentences))
    print("[대조] 시세 표 밖의 등락률: " + " · ".join(f"{name} {count}" for name, count in counts.items()))
    return "\n".join(lines)
