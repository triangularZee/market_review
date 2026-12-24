"""Last check on the finished text: our own working words and sectors nobody reported.

The prompt already forbids both. This is for the day the model does it anyway: it only
removes, never rewrites a reason, and a sentence that carries a stock's change is kept.
"""

from __future__ import annotations

import re

SENTENCE = re.compile(r"(?<=[가-힣)])\.\s+")
CHANGE = re.compile(r"\([^)]*[+-]?\d+(?:\.\d+)?%")
# "반도체주는 이유 기사 없이 동반 약세" -> "반도체주는 동반 약세"
NO_REASON = re.compile(
    r"(?:(?:별도의?|뚜렷한|구체적인?|확인된|특별한)\s*)?이유\s*(?:기사|재료)(?:를|가|는|은)?\s*"
    r"(?:(?:찾지 못한|확인되지 않은|확인 안 된|없는)(?:\s*(?:채|가운데|상태에서|상태로))?|없이|부재(?:로|\s*속에?)?|미확인(?:\s*속에?)?)\s*"
)
INTERNAL = re.compile(
    r"이유\s*기사|이유\s*미확인|움직임만 쓸 종목|원인 후보|원인 아님|주가 언급 없는 소식|\[마감 정리\]|raw data|원자료|컨텍스트|수집 데이터|</?(?:news|telegram|market|top_value|etf_flow)", re.I
)
# How a sector may be named in the material (Korean, Chinese, Japanese, English).
SECTORS = {
    "방산": r"방산|방위|국방|군수|軍工|军工|國防|国防|防衛|防卫|防務|defen[cs]e|aerospace",
    "로봇": r"로봇|機器人|机器人|ロボ|robot",
    "(?:저궤도 ?)?위성": r"위성|衛星|卫星|航天|星鏈|星链|satellite|스페이스X|SpaceX",
    "원전": r"원전|원자력|원자로|核電|核电|核能|原発|原子力|nuclear|uranium",
    "조선": r"조선|造船|船舶|shipbuild",
    "보안": r"보안|資安|资安|網絡安全|网络安全|サイバー|セキュリティ|cyber|security",
    "게임": r"게임|遊戲|游戏|手游|ゲーム|gam(?:e|ing)",
}
# A stock's previous day is not in the material, so "반락/속락" would be a guess.
TURN = re.compile(r"([^\s,·(]+)(\([+-]?\d+(?:\.\d+)?%\)[^().,]{0,25}?)(반락|속락|반등|속등)")
INDEX = re.compile(r"지수|코스피|코스닥|니케이|항셍|TAIEX|CSI|종합|나스닥|NASDAQ|S&P|다우|225|300|500", re.I)
# "SK하이닉스(+0.08%)는 펀드 출자 공시 영향으로 강보합": a move under 1% is not explained.
SMALL_MOVE = re.compile(
    r"([^\s,·(]+)(\([+-]?0(?:\.\d+)?%\)(?:은|는|이|가|도)\s)"
    r"(?:(?!\([+-]\d)(?!\.\s).){2,90}?(?:영향(?:\s?거론)?으로|여파로|힘입어|덕분에|탓에|때문에)\s"
)
HEADING = re.compile(r"(?m)^\[(한국|미국|중국|홍콩|일본|대만)\]\s*$")


def _by_country(text: str) -> dict[str, str]:
    """{'': text before the first heading, '대만': ..., ...}"""
    parts = HEADING.split(text)
    sections = {"": parts[0]}
    for country, body in zip(parts[1::2], parts[2::2]):
        sections[country] = sections.get(country, "") + body
    return sections


def _drop_sentences(line: str, unwanted) -> str:
    """The line without the sentences that match; '' when none is left."""
    lead = re.match(r"\s*(?:[•\-]\s*)?", line).group(0)
    kept = [s for s in SENTENCE.split(line[len(lead):]) if not unwanted(s)]
    return lead + ". ".join(kept) if kept else ""


def drop_internal_wording(report: str) -> str:
    lines = []
    for line in report.splitlines():
        if INTERNAL.search(line):
            fixed = NO_REASON.sub("", line)
            if INTERNAL.search(fixed):
                fixed = _drop_sentences(fixed, INTERNAL.search)
            print(f"[점검] 내부 문구 제거: {line.strip()[:70]}")
            if not fixed:
                continue
            line = fixed
        lines.append(line)
    return "\n".join(lines)


def drop_unreported_sectors(report: str, context: str) -> str:
    """A sector named for a country whose material never mentions it is taken out."""
    material = _by_country(context)
    shared = "\n".join(re.findall(r"(?s)<telegram:.*?(?=\n<telegram:|\n\[|\Z)", context))
    country, lines = "", []
    for line in report.splitlines():
        heading = HEADING.match(line)
        if heading:
            country = heading.group(1)
        source = material[country] + shared if country in material and country else context
        for word, names in SECTORS.items():
            if not re.search(word, line) or re.search(names, source, re.I):
                continue
            fixed = re.sub(rf"(?:·|,\s?){word}(?=주|업|\s|·|,|$)", "", line)
            fixed = re.sub(rf"{word}(?:·|,\s?)", "", fixed)
            if re.search(word, fixed):
                fixed = _drop_sentences(fixed, lambda s: re.search(word, s) and not CHANGE.search(s))
            outcome = "확인 필요(남겨 둠)" if re.search(word, fixed) else "제거"
            print(f"[점검] 재료에 없는 업종 {outcome}: {country} {line.strip()[:70]}")
            line = fixed
            if not line:
                break
        else:
            lines.append(line)
    return "\n".join(lines)


def plain_direction(report: str) -> str:
    """'레이져테크(-3.44%) 반락' -> '하락'. Indices keep the word: their history is reported."""

    def plain(match):
        if INDEX.search(match[1]) or re.fullmatch(r"[\d.]+", match[1]) or re.search(r"(?:지수|증시|시장)[은는이가의]?\s*$", match[2]):
            return match[0]
        return match[1] + match[2] + ("하락" if match[3] in {"반락", "속락"} else "상승")

    return TURN.sub(plain, report)


def drop_forced_reasons(report: str) -> str:
    """Leave the move, take out the reason, when a single stock moved less than 1%."""

    def bare(match):
        if INDEX.search(match[1]) or re.fullmatch(r"[\d.]+", match[1]):
            return match[0]
        print(f"[점검] 1% 미만 등락의 이유 제거: {match[0].strip()[:70]}")
        return match[1] + match[2]

    return SMALL_MOVE.sub(bare, report)


def name_the_exchange(report: str) -> str:
    """The STAR 50 is a Shanghai index and ChiNext a Shenzhen one; say so when a line about
    one exchange cites the other's."""
    country, lines = "", []
    for line in report.splitlines():
        heading = HEADING.match(line)
        if heading:
            country = heading.group(1)
        if country == "중국" and re.match(r"\s*[•\-]\s*심천", line):
            line = re.sub(r"(?<!상해 )과창(?:50|판)", lambda m: "상해 " + m[0], line)
        elif country == "중국" and re.match(r"\s*[•\-]\s*상해", line):
            line = re.sub(r"(?<!심천 )창업판", "심천 창업판", line)
        lines.append(line)
    return "\n".join(lines)


def check(report: str, context: str) -> str:
    """Never let the check itself stop a review."""
    try:
        report = name_the_exchange(plain_direction(drop_forced_reasons(report)))
        return drop_unreported_sectors(drop_internal_wording(report), context)
    except Exception as exc:  # noqa: BLE001
        print(f"[점검] 건너뜀: {type(exc).__name__}: {exc}")
        return report
