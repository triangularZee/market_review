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
    r"이유\s*기사|이유\s*미확인|움직임만 쓸 종목|원인 후보|원인 아님|주가 언급 없는 소식|\[마감 정리\]|raw data|원자료|컨텍스트|수집 데이터|</?(?:news|telegram|market|top_value)", re.I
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


def check(report: str, context: str) -> str:
    """Never let the check itself stop a review."""
    try:
        return drop_unreported_sectors(drop_internal_wording(report), context)
    except Exception as exc:  # noqa: BLE001
        print(f"[점검] 건너뜀: {type(exc).__name__}: {exc}")
        return report
