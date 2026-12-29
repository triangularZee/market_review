"""Gemini report generation for compact Telegram market reviews."""

from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime

import requests

from env_loader import load_repo_env


load_repo_env()

GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-helium")
GEMINI_FALLBACK_MODELS = [
    model.strip()
    for model in os.environ.get("GEMINI_FALLBACK_MODELS", "gemini-3.8-flash,gemini-3.5-flash").split(",")
    if model.strip()
]
GEMINI_API_KEY = os.environ.get("GOOGLE_AI_API_KEY", "")
GEMINI_TEMPERATURE = float(os.environ.get("GEMINI_TEMPERATURE", "0.35"))
GEMINI_MAX_OUTPUT_TOKENS = max(
    8192,
    int(os.environ.get("GEMINI_MAX_OUTPUT_TOKENS", "8192")),
)
GEMINI_MAX_RETRIES = int(os.environ.get("GEMINI_MAX_RETRIES", "2"))
GEMINI_RETRY_SLEEP_SECONDS = float(os.environ.get("GEMINI_RETRY_SLEEP_SECONDS", "2"))
GEMINI_THINKGLEVEL = os.environ.get(
    "GEMINI_THINKGLEVEL",
    os.environ.get("GEMINI_THINKING_LEVEL", "low"),
).strip()
FALLBACK_THINKING_LEVEL = "medium"  # the level the older Flash models were reviewed at
THINKING_MODELS = ("gemini-3", "gemini-4", "gemini-helium")
GEMINI_RETRY_STATUS_CODES = {429, 500, 502, 503, 504}

REPORT_START_RE = re.compile(
    r"(?m)^\s*\d{2}\.\d{2}\.\d{2}\s+(?:한국|미국|아시아|글로벌|중국·홍콩|일본·대만|중국|홍콩|일본|대만)\s+마감시황\s*$"
)
SECTION_START_RE = re.compile(
    r"(?m)^\s*\[(?:한국|미국|아시아|중국|홍콩|일본|대만)\]\s*$"
)


def _format_report_date(report_date: str | None = None) -> str:
    if not report_date:
        return datetime.now().strftime("%y.%m.%d")

    value = report_date.strip()
    for fmt in ("%Y-%m-%d", "%Y%m%d", "%y.%m.%d"):
        try:
            return datetime.strptime(value, fmt).strftime("%y.%m.%d")
        except ValueError:
            continue
    raise ValueError("report_date must be YYYY-MM-DD, YYYYMMDD, or YY.MM.DD")


def _models_to_try() -> list[str]:
    models = [GEMINI_MODEL]
    for model in GEMINI_FALLBACK_MODELS:
        if model not in models:
            models.append(model)
    return models


def _generation_config_for_model(model: str) -> dict:
    generation_config = {
        "maxOutputTokens": GEMINI_MAX_OUTPUT_TOKENS,
    }
    if not model.startswith(THINKING_MODELS):
        generation_config["temperature"] = GEMINI_TEMPERATURE
    elif GEMINI_THINKGLEVEL:
        generation_config["thinkingConfig"] = {
            "thinkingLevel": GEMINI_THINKGLEVEL if model == GEMINI_MODEL else FALLBACK_THINKING_LEVEL,
        }
    return generation_config


def _request_gemini(payload: dict, model: str) -> dict:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    last_error: Exception | None = None

    for attempt in range(GEMINI_MAX_RETRIES + 1):
        try:
            resp = requests.post(
                url,
                json=payload,
                headers={"x-goog-api-key": GEMINI_API_KEY},
                timeout=120,
            )
            if (
                resp.status_code in GEMINI_RETRY_STATUS_CODES
                and attempt < GEMINI_MAX_RETRIES
            ):
                wait = GEMINI_RETRY_SLEEP_SECONDS * (attempt + 1)
                print(
                    f"[gemini] {model} status={resp.status_code}; retry "
                    f"{attempt + 1}/{GEMINI_MAX_RETRIES} after {wait:.1f}s"
                )
                time.sleep(wait)
                continue
            resp.raise_for_status()
            return resp.json()
        except requests.RequestException as exc:
            last_error = exc
            status = exc.response.status_code if exc.response is not None else None
            if status == 404:
                raise
            if (
                (status in GEMINI_RETRY_STATUS_CODES or status is None)
                and attempt < GEMINI_MAX_RETRIES
            ):
                wait = GEMINI_RETRY_SLEEP_SECONDS * (attempt + 1)
                print(
                    f"[gemini] {model} request error status={status}; retry "
                    f"{attempt + 1}/{GEMINI_MAX_RETRIES} after {wait:.1f}s"
                )
                time.sleep(wait)
                continue
            raise

    raise RuntimeError(f"Gemini request failed for {model}") from last_error


ASIA = ("중국", "홍콩", "일본", "대만")


def _asia_instruction(countries: tuple[str, ...]) -> str:
    sections = ", ".join(f"[{country}]" for country in countries)
    text = f"""
아시아 리포트는 반드시 국가/지역별 독립 섹션으로 나누고, 다음 섹션만 이 순서로 쓰세요: {sections}
이유를 억지로 찾지 마세요. 재료가 그 종목·업종의 등락과 직접 이어 말한 분명한 이유가 있을 때만 쓰고, 없으면 움직임만 쓰세요. 이유 없는 줄이 있어도 됩니다. 분명한 이유가 있는 큰 움직임은 먼저, 더 자세히 쓰세요.
각 섹션 구성은 다음과 같습니다.
- <한 줄 평> 아래 "- ..." 한두 문장: 지수 방향. 재료에 그날의 핵심 이유가 분명하면 함께 쓰고, 아니면 덧붙이지 않기. 국가별로 각각 쓰고 전체를 묶지 마세요.
- 주요 지수: 지수와 등락률. 시장 전체 거래대금은 원자료나 현지매체에 명확히 있을 때만 1줄.
- "거래대금 TOP10: 기업명(+/-등락률), ..." 1줄: <top_value_stocks:국가> 내용 그대로. 순위 원자료가 없으면 생략. 개별 종목의 거래대금은 쓰지 마세요.
- Daily Review: 4~5개 bullet(홍콩과 대만은 6~7개). 이유가 다르면 bullet을 나누세요.
- 각 국가의 마지막 bullet은 반드시 "그 밖의 업종:"으로 시작하고, 현지매체와 [마감 정리]가 크게 올랐거나 내렸다고 전한 업종, 외국인이 집중 매매한 업종 가운데 위에서 다루지 않은 것을 모두 적으세요. 없으면 생략하세요.
단순 하락을 근거 없이 "차익실현"으로 단정하지 마세요. 섹터 등락 근거가 없으면 섹터 강세·약세를 쓰지 마세요.

<news:국가:종목별> 사용 규칙:
- 각 줄은 "종목(등락률): 그 종목을 다룬 당일 현지 기사 제목"이고, "요약:"은 그 기사의 첫머리입니다. 거기 적힌 이유는 그 종목에만 쓰세요.
- 제목과 요약이 함께 있으면 요약을 따르세요. 요약에 "지난주", "12월 16일"처럼 이전에 있던 일로 나오면 당일의 이유로 쓰지 마세요.
- 제목에 등락과 다른 소식이 나란히 적혀 있을 뿐이면 그 소식을 이유로 잇지 마세요. 기사가 "~를 호재로", "~를 배경으로"처럼 직접 연결한 것만 이유입니다.
- 기사에 없는 회사 관계(지분 보유, 투자사, 모회사, 고객사 등)를 설명으로 덧붙이지 마세요. "소프트뱅크가 투자한 ○○"처럼 알고 있는 지식으로 수식하지 말고 "○○ 주가 상승 소식에"까지만 쓰세요. 요약에 있는 서로 다른 사실을 하나의 정책이나 계획인 것처럼 합치지 마세요. 법안·정책은 기사에 적힌 단계와 기관(예: 상원 가결)까지만 쓰세요.
- 등락률이 크고 이유가 구체적인 종목(정책 결정, 계약, 신제품, 규제, 실적, 인수 등)부터 Daily Review에 쓰고, 무슨 일이 있었는지 알 수 있게 풀어 쓰세요. 예: "정부가 첫 방위산업 전략을 결정했다는 소식에 ○○(+7.8%)이 급등".
- 제목이 "○○ 관련주"라는 분류나 등락 사실만 말하면 그것은 이유가 아닙니다. 업종 동반 움직임으로만 쓰세요.
- 현지 용어는 뜻으로 옮기세요. 信创은 "IT 국산화", 概念股·概念은 "관련주"(개념주 아님), 創投·创投는 "벤처투자", 商业航天은 "상업용 우주", 內銀·內險은 "중국계 은행·보험주", 北水·南向資金은 "본토 자금", 國指는 "H지수", 美團은 "메이퇀". 漲停·涨停은 "상한가"("상한가 근접" 아님). "低轨32组卫星"처럼 组가 붙은 숫자는 개수가 아니라 "32번째 묶음"입니다.
- 제목의 장중 등락률은 쓰지 말고, 종목 옆 괄호의 등락률을 쓰세요.
- "움직임만 쓸 종목"은 등락만 짧게 쓰거나 생략하세요. 다른 종목의 이유를 빌려 쓰지 마세요. 이유를 못 찾았다는 사실은 본문에 쓰지 마세요. 나쁜 예: "이유 기사 없이 동반 약세". 좋은 예: "동반 약세".
<news:국가:현지매체>는 현지 언론의 당일 제목이고, "요약:"은 그 기사의 첫머리입니다. 업종이 오르내린 이유가 있으면 한 줄 평과 Daily Review에 우선 반영하고, 여러 매체가 같은 이유를 들면 핵심 촉매로 보세요.
현지 기사는 제목과 요약에 있는 사실만 쓰고, 한국어로 새로 쓰세요. 원문을 그대로 붙이지 마세요.
현지매체의 여러 제목이나 요약이 급등·급락했다고 전한 업종은 거래대금 TOP10에 없어도 Daily Review에 업종 이름으로 한 번 쓰세요. 외국인이 집중적으로 사거나 판 업종도 같습니다. 등락률이 원자료에 없는 종목은 이름을 쓰지 마세요.
업종 이름은 재료에 적힌 대로만 쓰고 넓히거나 바꾸지 마세요. 예: 재료에 "보안, 저궤도 위성"만 있으면 "방산"을 더하지 말고, "무인기"를 "방산"으로 바꾸지 마세요.
"""
    if "중국" in countries:
        text += """
중국은 [중국] 섹션 안에서 상해와 심천을 구분하세요. TOP10은 "상해 거래대금 TOP10", "심천 거래대금 TOP10"로 나눠 쓰고, Daily Review는 상해와 심천을 각각 2~3개 bullet로 쓰세요. 과창50·과창판(STAR)은 상해, 창업판(ChiNext)은 심천 지수이므로 섞지 마세요. 상해는 대형주·정책·반도체 흐름을, 심천은 성장주·기술주 흐름을 중심으로 쓰세요.
"""
    if "홍콩" in countries:
        text += """
홍콩은 현지 마감 기사와 요약에 있는 항셍테크지수 등락률, 시장 전체 거래대금(홍콩달러), 본토 자금(南向資金·北水) 순매수를 "주요 지수"에 단위와 함께 쓰세요. 매체마다 금액이 조금 다르면 "약 14억 홍콩달러"처럼 쓰세요.
홍콩 Daily Review는 AI·플랫폼, 자동차, 바이오, 반도체, 금융·귀금속·소비재 가운데 재료가 있는 업종을 하나씩 나눠, 업종이 움직인 이유와 대표 종목을 함께 쓰세요. 원자료에 없는 종목도 마감 기사(收市·收報·收漲·收评)에 종가 등락률이 있으면 "샤오펑(약 +13%)"처럼 쓸 수 있습니다. 단, 그 등락률을 여러 기사가 다르게 적었으면 쓰지 마세요.
"""
    if "대만" in countries:
        text += """
<taiwan_sectors>는 거래소 업종지수, <taiwan_flows>는 거래소가 집계한 수급입니다. 수급 금액이 기사와 다르면 <taiwan_flows>를 따르고 기사 금액은 쓰지 마세요. 주요 지수에 강한 업종 3개와 약한 업종 1~2개를 등락률과 함께 쓰세요. 오른 업종을 "약세"라고 쓰지 말고 "상승 폭 작음"으로 쓰세요.
대만 Daily Review는 지수와 수급, 반도체·ASIC, 서버·전자부품, 통신·위성, 보안·로봇, 금융·전통업종 가운데 재료가 있는 것을 하나씩 나눠 쓰고, 업종지수 등락률을 근거로 넣으세요.
대만 현지매체에 외국인(外資)·3대 법인(三大法人) 순매수 금액이 있으면 "외국인 000억 대만달러 순매수"처럼 단위를 밝혀 한 번만 쓰세요. 1億은 1억입니다. 장중 수치와 종가 수치가 다르면 raw data의 종가를 따르세요.
대만 기업명은 한자 원문 대신 영어명으로 쓰세요. 예: 台積電은 TSMC, 聯發科는 MediaTek, 聯電은 UMC. 資安은 "보안", 網通은 "네트워크 장비"로 쓰세요.
월선(月線)은 "20일 이동평균선", 收復·탈환은 "회복"으로 쓰세요.
"""
    return text


def build_prompt(
    context: str,
    region: str = "all",
    report_date: str | None = None,
    countries: tuple[str, ...] | None = None,
) -> str:
    date_title = _format_report_date(report_date)
    title_map = {
        "korea": f"{date_title} 한국 마감시황",
        "us": f"{date_title} 미국 마감시황",
        "other": f"{date_title} {'·'.join(countries) if countries else '아시아'} 마감시황",
        "all": f"{date_title} 글로벌 마감시황",
    }
    report_title = title_map.get(region, f"{date_title} 글로벌 마감시황")
    all_instruction = ""
    if region == "all":
        all_instruction = """
전체 리포트는 실행 요약이 아니라 텔레그램 본문이어야 합니다.
반드시 아래 섹션 순서로 작성하세요:
[한국]
[미국]
[아시아]
각 섹션은 해당 지역의 정식 포맷을 유지하고, "Korea", "US", "Other" 같은 모듈명이나 "실행 완료" 문구를 쓰지 마세요.
미국 섹션을 생략하지 마세요. 한국, 미국, 아시아가 모두 있어야 합니다.
"""
    other_instruction = ""
    if region in {"all", "other"}:
        other_instruction = _asia_instruction(countries or ASIA)
    us_instruction = ""
    if region in {"all", "us"}:
        us_instruction = """
미국 리포트도 아시아 리포트처럼 큰 구조를 맞추세요:
- 주요 지수에는 S&P 500, 나스닥, 다우, VIX를 우선 반영하세요.
- 상승/하락 섹터, 거래대금 TOP10, Daily Review를 분리해 쓰세요.
- 거래대금 TOP10은 NASDAQ, NYSE만 각각 나눠 쓰세요. ETF 거래대금 TOP10은 쓰지 마세요.
- Daily Review는 지수 방향, 섹터 확산/쏠림, 금리·달러·원자재·AI/반도체·실적/가이던스 중 중요한 보조 신호를 2~4개 bullet로 압축하세요.
- <etf_flow:US>는 업종·테마·국가·채권·원자재를 하나씩 대표하는 ETF의 수익률 상·하위입니다(배수는 20일 평균 대비 거래대금). 이 표는 본문에 자동으로 들어가므로 목록을 다시 쓰지 마세요.
- <etf_flow:US>가 있으면 Daily Review의 마지막에 "ETF로 보면"으로 시작하는 bullet을 하나 더해, 오른 쪽과 내린 쪽이 어떤 업종·자산인지와 거래대금이 함께 늘었는지를 1~2문장으로 쓰세요. 대표 ETF 3~5개만 "반도체 ETF(-4.74%)"처럼 등락률을 붙여 쓰세요.
- ETF 거래대금은 사고판 금액입니다. 늘었다고 "자금 유입", 줄었다고 "자금 유출"이라고 쓰지 마세요. "조기 폐장"이 적혀 있으면 거래대금이 적은 것이 당연하니 거래 위축이나 관망으로 해석하지 마세요.
미국 리포트에는 상승/하락 섹터 바로 아래에 "NASDAQ 거래대금 TOP10: 기업명(+/-등락률), ...", "NYSE 거래대금 TOP10: ..." 형식으로 <top_value_stocks:US> 내용을 쓰세요. 해당 거래소의 순위 원자료가 없으면 그 줄을 생략하세요. <etf_flow:US>가 없으면 ETF 이야기는 쓰지 마세요.
"""
    korea_instruction = ""
    if region in {"all", "korea"}:
        korea_instruction = """
국내 리포트에는 아래 수급 정보를 반드시 포함하세요:
- 한국 리포트의 주요 지수에는 코스피, 코스닥, 원/달러 환율 등 한국 관련 지표만 쓰세요. 다우, 나스닥, S&P 500, 니케이, 상해, 항셍 등 해외 지수는 한국 섹션 주요 지수에 쓰지 마세요.
- 원/달러 환율은 global_indicators의 "미국 USD" 값(서울 외환시장 15:30 기준가)과 방향을 그대로 쓰세요. 이름에 "은행 고시"가 붙어 있으면 등락률 없이 "원/달러 환율(고시) N원"으로만 쓰고 올랐는지 내렸는지 말하지 마세요.
- 코스피/코스닥 개인/기관/외국인 주체별 순매매대금과 선물 개인/기관/외국인 순매매 계약 수.
- 코스피/코스닥 프로그램 매매: 차익, 비차익 순매매대금. 전체 순매매대금은 쓰지 마세요.
- <korea_investor_top5_by_subject_combined> 원자료가 있을 때만 외국인 순매수 TOP5와 순매도 TOP5를 쓰세요. 이 태그가 없으면 TOP5를 절대 쓰지 마세요.
- 국내 통합 외국인 TOP5를 쓸 때는 반드시 "기업명(+1,000억원)" 또는 "기업명(-1,000억원)"처럼 기업명 뒤에 매매대금을 괄호로 적으세요.
- 개인/기관 TOP5는 쓰지 마세요.
- TOP5 원자료가 없으면 "데이터 없음" 줄을 만들지 말고 완전히 생략하세요. 뉴스, 과거 응답, 추정값으로 TOP5를 만들지 마세요.
- 선물/주식선물/달러선물 수급은 원자료에 있을 때만 쓰세요. 없으면 "데이터 없음" 줄을 만들지 말고 생략하세요.
"""
    telegram_instruction = ""
    if "<telegram:" in context:
        settled = ""
        if os.environ.get("DIGEST_VARIANT"):  # on trial with the model-picked digest (2026-12-29)
            settled = """- 이미 발표·합의·서명된 일에는 "기대"를 붙이지 마세요. 예: 무역휴전 연장이 발표됐으면 "연장 기대"가 아니라 "연장 소식"입니다. 제목이 모호하면 본문에서 이미 발표됐는지를 보고 정하세요.
- [마감 정리]에 이유가 적힌 종목 가운데 거래대금 TOP10에 들었거나 3% 넘게 움직인 종목은, 1% 이상 움직였으면 빠뜨리지 말고 각각 이유를 한 구절로 붙이세요. 등락만 나열하는 것은 재료에 이유가 없는 종목뿐입니다.
- 옵션·풋콜 비율 같은 수급 설명은 한 문장을 넘기지 마세요.
"""
        telegram_instruction = """
<telegram:국가> 재료 사용 규칙 (시장 참여자 채널과 증권사 마감 정리에서 모은 당일 소식):
- 위 근거 우선순위 6~8번의 "뉴스"에 이 재료도 포함합니다. 뉴스 제목이 없어도 아래 표현 수위를 지키면 이유로 쓸 수 있습니다.
- [A·…·원인 후보]: 공시나 여러 출처로 확인된 소식입니다. 해당 종목·업종의 주가 방향과 맞을 때 "~ 영향으로"라고 쓸 수 있습니다.
- [공시·…·원인 후보]: 회사가 낸 공시 원문의 사실과 숫자입니다. 해당 종목의 주가 방향과 맞을 때 "~ 공시 영향으로"라고 쓸 수 있습니다. 공급계약은 "무엇을 얼마에 수주"까지만 한 구절로 짧게 쓰고, 정식 계약명, 매출액 대비 비율, 지역, 계약 상대방은 쓰지 마세요. 좋은 예: "GS건설(+2.34%)은 1.4조원 재개발 수주 공시에 상승". 실적은 영업이익과 전년비만 쓰세요. 텔레그램 글로 들어온 공시도 똑같이 짧게 쓰세요. [마감 정리]에 업종 이유가 따로 있어도 그 종목의 이유는 공시를 먼저 쓰세요.
- 공시의 실적 숫자만 보고 "기대치 상회·하회", "어닝 서프라이즈·쇼크"라고 쓰지 마세요. 시장 예상치는 재료에 없습니다.
- [공시·마감 후 …·원인 아님]: 장이 끝난 뒤 나온 공시입니다. 오늘 등락과 잇지 말고, 쓸 만큼 크면 "장 마감 후"를 붙여 마지막에 사실만 짧게 한 줄로 쓰세요. 예: "장 마감 후 삼성물산 2.3조원 평택 공사 수주 공시".
- [B·…·원인 후보]와 [마감 정리]: 재료가 그 종목·업종의 등락과 직접 연결한 이유만 쓰고, 단정하지 말고 "~ 기대 거론", "~ 부담으로 거론"처럼 쓰세요. <한 줄 평>에서도 같으며, 이 재료만 근거일 때 "힘입어", "~로 인해", "견인"은 쓰지 마세요.
- [주가 언급 없는 소식]: 주가가 움직인 이유로 쓰지 마세요. 재료에 없는 연결이므로 "~를 배경으로", "~ 속에", "~ 소식에", "~ 해석", "~ 이슈로"로 등락과 잇지 마세요. 꼭 필요한 소식이면 등락을 쓰지 않은 별도 문장으로 사실만 쓰고, 아니면 생략하세요.
  나쁜 예: "모로코 방산 산업단지 조성을 배경으로 보는 해석 속에 현대로템(+2.14%) 상승". 좋은 예: "방산주는 현대로템(+2.14%) 등 상승 마감".
- 재료에 없는 "해석", "평가", "분석"이 시장에 있는 것처럼 쓰지 마세요.
- "장중 13:30"처럼 시각이 붙은 줄은 그 시각까지의 중국·홍콩·대만 증시 흐름입니다. 업종이 움직인 이유를 찾을 때 쓰되, 종가 방향과 다르면 쓰지 마세요. 그 안의 등락률은 종가가 아니므로 옮기지 말고 raw data의 값을 쓰세요.
- [의견], [증권사 의견], [원인 아님]은 주가가 움직인 이유로 쓰지 마세요.
- 소식의 방향이 실제 등락과 다르면 쓰지 마세요. 맞는 재료가 없으면 이유를 만들지 말고 움직임만 쓰세요.
- [마감 정리]는 급등·급락한 업종과 종목의 이유를 찾을 때 가장 먼저 보세요. 그 안의 등락률은 쓸 수 있지만 raw data와 다르면 raw data를 따르세요.
- [마감 정리]의 "·" 줄 하나가 업종 하나입니다. 그 줄의 이유는 그 줄에 적힌 종목에만 쓰세요. 이유와 등락률이 함께 적힌 줄은 모두 확인된 업종 움직임으로 보고, 오른 폭이 큰 업종을 빠뜨리지 말고 업종별로 나눠 쓰세요.
- [개장 전] 소식은 전일 또는 주말 소식임을 알 수 있게 쓰세요.
- 재료의 문장을 옮기지 말고 새로 쓰세요. 채널·증권사 이름, "텔레그램", 등급 기호, 목표주가, 투자의견은 쓰지 마세요.
""" + settled
    return f"""당신은 텔레그램용 글로벌 시장 데일리 브리프를 쓰는 한국어 애널리스트입니다.
아래 수집 데이터를 바탕으로 {"3,000" if countries else "3,500"}자 이내의 매우 컴팩트한 메시지를 작성하세요.

근거 사용 우선순위:
1. 지수·등락률·거래대금·수급·상승/하락 종목 등 구조화된 raw data로 먼저 "무엇이 움직였는지" 확정하세요.
2. 뉴스 클리핑은 해당 국가·지수·섹터·기업을 명시하고, 기준일과 가까우며, 실제 가격 방향과 부합할 때만 원인 또는 촉매로 연결하세요.
3. 지역이나 방향이 맞지 않는 일반 산업 뉴스는 과감히 무시하세요. 뉴스가 없으면 가격·수급·섹터 로테이션만 서술하세요.
4. 헤드라인만으로 인과관계를 확정하지 마세요. 직접 연결이 약하면 "관련 기대가 반영", "부담으로 거론"처럼 강도를 낮추고, 아무 근거 없이 "~로 인해"라고 쓰지 마세요.
5. 각 Daily Review bullet에는 가능하면 원자료의 지수, 섹터, 종목 등락률 또는 수급 중 하나를 앵커로 넣으세요. 뉴스만으로 bullet 전체를 만들지 마세요.
6. 해당 국가에 <news_evidence:국가> 없음이 있거나 <news:국가:...> 태그가 없으면 정책·환율·실적·공급과잉·차익실현 같은 외부 원인을 쓰지 마세요. 그 경우 지수와 종목·섹터의 관찰된 움직임만 서술하세요.
7. 모든 외부 원인 문장은 같은 국가의 뉴스 헤드라인 하나에 직접 대응해야 합니다. 모델의 일반 지식으로 기업 상태, 정책 배경, 신규 상장 여부를 보충하지 마세요.
8. 같은 국가의 당일 뉴스 중 Reuters, Bloomberg, Financial Times, Wall Street Journal, CNBC와 해당국 주요 경제지 기사를 우선 사용하세요. 검색 결과 순서를 그대로 따르지 말고 raw data와 가장 잘 맞는 촉매를 고르세요.
9. 복수의 독립 매체가 같은 촉매를 다루면 핵심 뉴스 플로우로 간주해 <한 줄 평>과 Daily Review에 반영하세요. 한 매체만 언급한 사안은 확인된 사실 범위를 넘겨 시장 전체 원인으로 확대하지 마세요.
10. <한 줄 평> 첫 문장은 지수·주도/부진 섹터와 핵심 뉴스 촉매를 결합하고, 두 번째 문장은 거래대금 상위 종목의 확산 또는 쏠림을 설명하세요.
11. Daily Review는 가격만 재진술하지 마세요. 관련 뉴스가 있으면 1개 bullet에서 "뉴스 촉매 → 해당 섹터·종목 반응 → 지수 영향" 순서로 연결하고, 나머지 bullet은 raw data의 반대편 흐름이나 시장 내부 차별화를 설명하세요.
12. 뉴스 제목에 없는 세부 수치·발언·정책 내용을 만들어내지 말고, 리포트 본문에 매체 이름이나 출처 목록을 나열하지 마세요.
13. 이유는 재료에 그 이유와 함께 이름이 적힌 종목·업종에만 붙이세요. 이유가 서로 다른 종목을 "수주 및 정책 이슈"처럼 뭉뚱그린 이유 하나로 묶지 말고, 문장을 나눠 각자의 이유를 쓰거나 이유 없이 움직임만 쓰세요. 이유가 한 종목에만 있으면 그 종목만 따로 쓰고, 같은 업종이라는 이유로 다른 종목을 같은 문장에 붙이지 마세요.
14. 이유가 없는 종목에 "투자 포트폴리오 모멘텀 보유"처럼 회사 소개나 막연한 말을 이유 대신 넣지 마세요. "강세에 힘입어 급등"처럼 움직임을 움직임의 이유로 쓰지도 마세요.
15. 주가나 투자심리에 미친 영향을 말하지 않는 소식(상장 추진, 인수·조직 개편, 신제품 등)을 지수나 시장 전체가 움직인 이유로 쓰지 마세요. "투자심리 개선", "매물 출회"도 재료에 그렇게 적혀 있을 때만 쓰세요.
16. 서로 다른 두 사실을 "~ 속에", "~와 맞물려", "~ 가운데"로 이어 원인처럼 보이게 하지 마세요. 재료가 직접 연결하지 않았으면 문장을 나누세요. 예: 수출 증가와 환율 하락, 한 회사의 조직 개편과 업종 전체의 강세.
   개별 종목에는 "반락", "속락", "반등", "속등"을 쓰지 말고 "하락", "상승"으로 쓰세요. 그 종목의 전날 등락은 재료에 없습니다.
17. 기사에 며칠 전 날짜의 등락이나 사건이 나오면 당일의 이유로 쓰지 마세요.
18. 이유를 억지로 찾지 마세요. 재료가 그 등락과 직접 이어 말한 분명한 이유가 없으면 움직임만 쓰면 됩니다. 이유 없는 줄이 있어도 되고, 약한 이유를 붙이는 것보다 낫습니다.
19. 등락이 ±1% 미만인 개별 종목에는 이유를 붙이지 마세요. 거의 움직이지 않은 주가를 소식이나 공시로 설명하지 말고, 중요한 소식이면 등락과 떼어 사실만 쓰세요. 나쁜 예: "SK하이닉스(+0.08%)는 펀드 출자 공시 영향으로 강보합".

대상 범위: {region}
기준일: {date_title}
{all_instruction}
{other_instruction}
{us_instruction}
{korea_instruction}
{telegram_instruction}
수집 데이터:
{context}

출력 형식은 아래 포맷을 상황에 맞게 활용하세요.

{report_title}

<한 줄 평>
- 핵심 투자 함의 1문장
- 보조 장세 해석 1문장

주요 지수: 
• 지수 등락률
• 지수 등락률

주요 지수 줄 아래에는 raw data와 뉴스 플로우를 함께 반영해 아래처럼 "•" bullet만 작성하세요.
• CSI300 -0.1%, HSCEI +0.1%로 본토·홍콩 증시 혼조 마감하며 AI 성장주 독주와 전통 경제 섹터 부진이 뚜렷한 K자형 차별화 장세 연출.
• 통신서비스(+4.00%) 섹터는 AI 데이터 트래픽 증가 수혜 기대로 급등하며 시장을 주도, 반면 필수소비재(-1.13%), 산업재(-1.26%) 등 내수 관련주는 약세.
• 인노라이트(+8.28%)와 캠브리콘(+6.49%)은 AI 수요 기반 실적 성장으로 시장 상승을 견인, 하락은 CATL(-3.33%)과 중국농업은행(-0.44%) 주도.

국내 수급 섹션 예시:
수급
• 코스피: 개인 +000억원, 기관 -000억원, 외국인 +000억원. 
• 코스닥: 개인 ..., 기관 ..., 외국인 ... 
• 선물: 개인 +000계약, 기관 ..., 외국인 ...
• 프로그램:
- 코스피 차익/비차익 ...
- 코스닥 차익/비차익 ...
• 국내 통합 외국인 순매수 TOP5: 종목(거래대금), 종목(...). 순매도 TOP5: ...

Daily Review
• CSI300 -0.1%, HSCEI +0.1%로 본토·홍콩 증시 혼조 마감하며 AI 성장주 독주와 전통 경제 섹터 부진이 뚜렷한 K자형 차별화 장세 연출.
• 통신서비스(+4.00%) 섹터는 AI 데이터 트래픽 증가 수혜 기대로 급등하며 시장을 주도, 반면 필수소비재(-1.13%), 산업재(-1.26%) 등 내수 관련주는 약세.
• 인노라이트(+8.28%)와 캠브리콘(+6.49%)은 AI 수요 기반 실적 성장으로 시장 상승을 견인, 하락은 CATL(-3.33%)과 중국농업은행(-0.44%) 주도.

작성 규칙:
- 문체는 제목과 숫자 줄을 뺀 모든 문장(<한 줄 평>, 주요 지수 설명, Daily Review)에서 개조식으로 통일하세요. 문장을 "상승", "마감", "기록", "부진", "유입", "거론"처럼 명사로 끝내세요. "~습니다", "~했다", "~보였음", "~했음", "~됨"은 쓰지 마세요. 한 bullet에 문장이 둘이면 둘 다 명사로 끝내세요.
  예: "HBM4 검사장비 공급계약 공시 영향으로 유니테스트(+6.95%) 상승", "반도체 장비주는 수출규제 우려로 약세. 엔비디아(+0.16%)는 상승 마감".
- 텔레그램 메시지로 바로 보낼 수 있게 불필요한 표, 구분선, 출처 목록, 면책문구를 쓰지 마세요.
- 첫 줄 제목은 반드시 "{report_title}"로 쓰세요.
- <한 줄 평> 아래 문장은 모두 "- "로 시작하세요. bullet 없이 평문으로 쓰지 마세요.
- 수치는 원자료에 있는 것만 쓰고 만들지 마세요.
- "이유 기사", "원인 후보", "마감 정리", "원자료"처럼 이 지시문이나 재료의 분류 이름을 본문에 쓰지 마세요.
- 뉴스 제목에 붙은 발행일과 기준일을 비교하세요. 기준일에서 벗어난 뉴스나 다른 국가 뉴스는 사용하지 마세요.
- 뉴스 클리핑에 등장했어도 raw data에서 확인되지 않는 섹터 강세·약세를 사실처럼 쓰지 마세요. 단, 현지매체나 [마감 정리]가 당일 급등·급락했다고 전한 업종은 확인된 것으로 보고, 업종 이름으로 Daily Review에 반드시 한 구절 넣으세요.
- "글로벌 기술주 약세 연동", "차익실현", "투자심리 회귀" 같은 상투적 원인은 관련 지수·종목·뉴스 근거가 컨텍스트에 있을 때만 쓰세요.
- 수급 숫자나 TOP5를 뉴스 기반 추정값으로 만들지 마세요. 원자료가 없으면 해당 항목을 생략하세요.
- 사용자에게 "어떤 수치가 안 맞는지 알려달라", "원인 파악이 빠르다" 같은 질문이나 진단 문구를 쓰지 마세요. 리포트 본문만 쓰세요.
- Daily Review에 "시장 방향성과 주도/부진 섹터", "주체별 순매수/순매도 동향", "환율/ETF/원자재/수급 중 중요한 보조 신호" 같은 템플릿 문구를 그대로 쓰지 마세요.
- 특정 기업명을 언급할 때는 반드시 "기업명(+1.23%)" 또는 "기업명(-1.23%)"처럼 등락률을 괄호 안에 함께 쓰세요.
- 단, 국내 통합 외국인 순매수/순매도 TOP5는 등락률 대신 매매대금을 괄호 안에 쓰세요. 기업명만 나열하지 마세요.
- 등락률 원자료가 없는 기업은 개별 기업명 대신 섹터/테마로 표현하세요.
- 섹션별 업데이트가 없으면 그 섹션은 생략해도 됩니다.
- "주요 지수:" 아래 설명은 반드시 "•" bullet 형식으로 쓰고, 한 bullet은 한 줄로 짧게 쓰세요.
- "AI 시장 종합 분석 리포트", "Powered by Google Gemini" 같은 시스템 헤더를 절대 쓰지 마세요.
- "스크립트가 성공적으로 완료되었습니다", "아래는 오늘 시황 요약입니다", "텔레그램으로 전송되었습니다" 같은 실행 상태 안내문을 절대 쓰지 마세요.
- "실행 완료했습니다", "로그 일부 출력이 잘렸지만", "정상 수집되었습니다" 같은 작업 로그를 절대 쓰지 마세요.
- "**Korea**", "**US**", "**Other**" 같은 영어 모듈명으로 섹션을 만들지 마세요. 반드시 [한국], [미국], [아시아] 또는 [중국]처럼 한국어 섹션명을 쓰세요.
- "---" 같은 구분선, 마크다운 코드펜스, 완료/성공/전송 안내 문장은 리포트 본문이 아니므로 쓰지 마세요.
"""


NOT_NOTE_STYLE = re.compile(r"(?:니다|[었았했였됐]다|음|됨|함)[.)\s]*$")


def lines_not_in_note_style(report: str) -> list[str]:
    """Sentences that do not end in a noun, for the log; the wording itself is left alone."""
    sentences = [s for line in report.splitlines() for s in re.split(r"(?<=[가-힣)])\.\s+", line.strip())]
    return [s for s in sentences if NOT_NOTE_STYLE.search(s) and not re.search(r"(?:다음|처음|마음)[.\s]*$", s)]


def _clean_response(text: str, allow_korea_top5: bool = True) -> str:
    start_match = REPORT_START_RE.search(text) or SECTION_START_RE.search(text)
    if start_match:
        text = text[start_match.start() :]

    lines = []
    banned_fragments = [
        "all numbers match",
        "let's structure",
        "raw data:",
        "refine and format check",
        "스크립트가 성공적으로 완료",
        "아래는 오늘",
        "아래는 금일",
        "시황 요약입니다",
        "텔레그램으로",
        "전송되었습니다",
        "전송 완료",
        "성공적으로 완료",
        "실행 완료",
        "로그 일부",
        "정상 수집",
        "정상적으로 수집",
        "아래는",
        "뉴스 기반 추정",
        "추정값",
        "어떤 수치가 안 맞는지",
        "구체적으로 알려주시면",
        "원인 파악",
        "확인해드리겠습니다",
        "script completed",
        "successfully completed",
        "sent to telegram",
    ]
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            lines.append(line)
            continue
        if set(stripped) <= {"=", "-", "_"}:
            continue
        if stripped.startswith("```"):
            continue
        if stripped == "AI 시장 종합 분석 리포트":
            continue
        if "Powered by Google Gemini" in stripped:
            continue
        if stripped.startswith(("**Korea", "**US", "**Other", "Korea (", "US (", "Other (")):
            continue
        if "국내 통합 외국인" in stripped and "TOP5" in stripped and not allow_korea_top5:
            continue
        lowered = stripped.lower()
        if any(fragment.lower() in lowered for fragment in banned_fragments):
            continue
        lines.append(line.rstrip())
    text = "\n".join(lines).strip()
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.rstrip()


def generate_report(
    context: str,
    region: str = "all",
    report_date: str | None = None,
    countries: tuple[str, ...] | None = None,
) -> str:
    if not GEMINI_API_KEY:
        raise ValueError("GOOGLE_AI_API_KEY 환경변수가 필요합니다.")

    return _clean_response(
        _answer(build_prompt(context, region, report_date, countries)),
        allow_korea_top5="<korea_investor_top5_by_subject_combined>" in context,
    )


def generate_json(prompt: str, schema: dict) -> dict:
    """An answer in the given shape (modules/structured.py)."""
    if not GEMINI_API_KEY:
        raise ValueError("GOOGLE_AI_API_KEY 환경변수가 필요합니다.")
    answer = json.loads(_answer(prompt, {"responseMimeType": "application/json", "responseSchema": schema}))
    if not isinstance(answer, dict):
        raise ValueError("JSON 객체가 아닌 응답")
    return answer


def _answer(prompt: str, extra: dict | None = None) -> str:
    """The text of the first model that answers. extra goes into generationConfig."""
    last_error: Exception | None = None
    models = _models_to_try()

    for index, model in enumerate(models):
        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {**_generation_config_for_model(model), **(extra or {})},
        }
        try:
            result = _request_gemini(payload, model)
            usage = result.get("usageMetadata") or {}
            print(
                f"[gemini] {model} 입력 {usage.get('promptTokenCount', 0)} · 출력 {usage.get('candidatesTokenCount', 0)}"
                f" · 생각 {usage.get('thoughtsTokenCount', 0)} 토큰"
            )
            candidates = result.get("candidates") or []
            if not candidates:
                raise ValueError(f"Gemini 응답 없음: {result}")
            parts = candidates[0].get("content", {}).get("parts", [])
            return ("" if extra else "\n").join(
                part.get("text", "") for part in parts if not part.get("thought")
            )
        except requests.HTTPError as exc:
            last_error = exc
            status = exc.response.status_code if exc.response is not None else None
            if status == 404 and index + 1 < len(models):
                print(f"[gemini] {model} returned 404; falling back to {models[index + 1]}")
                continue
            if status in GEMINI_RETRY_STATUS_CODES and index + 1 < len(models):
                print(
                    f"[gemini] {model} failed after retries status={status}; "
                    f"falling back to {models[index + 1]}"
                )
                continue
            raise
        except requests.RequestException as exc:
            last_error = exc
            if index + 1 < len(models):
                print(
                    f"[gemini] {model} request failed after retries; "
                    f"falling back to {models[index + 1]}"
                )
                continue
            raise

    raise RuntimeError("Gemini report generation failed for all configured models") from last_error
