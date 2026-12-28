"""Sector moves in China, Hong Kong and Japan, each from an index of that market.

  중국   Shenwan level-1 industries (31), read from Tencent
  홍콩   Hang Seng Composite industry indices (12), read from Eastmoney
  일본   TOPIX sector indices (33), from the exchange itself
Taiwan's come with the exchange's own table (global_market_analyzer).
Every source states its date, and another day's numbers are never used.
"""

from __future__ import annotations

import json

import requests

HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
SHENWAN = {
    "801010": "농림축산", "801030": "화학", "801040": "철강", "801050": "비철금속", "801080": "전자", "801110": "가전", "801120": "음식료",
    "801130": "섬유·의류", "801140": "경공업", "801150": "제약·바이오", "801160": "유틸리티", "801170": "운송", "801180": "부동산", "801200": "유통",
    "801210": "서비스", "801230": "복합기업", "801710": "건자재", "801720": "건설", "801730": "전력설비·배터리", "801740": "방산", "801750": "소프트웨어",
    "801760": "미디어", "801770": "통신장비", "801780": "은행", "801790": "증권·보험", "801880": "자동차", "801890": "기계", "801950": "석탄",
    "801960": "석유화학", "801970": "환경", "801980": "화장품",
}
HANG_SENG = {
    "EN": "에너지", "MT": "원자재", "IN": "산업재", "CD": "경기소비재", "CS": "필수소비재", "CH": "헬스케어", "TC": "통신", "UT": "유틸리티", "FN": "금융",
    "PC": "부동산·건설", "IT": "정보기술", "CO": "복합기업",
}
TOPIX = {
    "FisheriesAgricultureForestry": "수산·농림", "Mining": "광업", "Building": "건설", "Food": "식품", "Textile": "섬유", "PulpPaper": "제지", "Chemistry": "화학",
    "Nostrum": "제약", "OilCoal": "석유·석탄", "Rubber": "고무", "GlassStone": "유리·토석", "steel": "철강", "NonferrousMetal": "비철금속", "Metal": "금속제품",
    "Machine": "기계", "Electronic": "전기기기", "Transport": "자동차·운송장비", "Precision": "정밀기기", "Other": "기타 제품", "ElectricityGas": "전력·가스",
    "LandTransport": "육상운송", "MarineTransport": "해운", "AirTransport": "항공", "WarehouseTransport": "창고·물류", "InformationCommunication": "정보통신",
    "Wholesale": "종합상사·도매", "Retail": "소매", "bank": "은행", "InstrumentCommoditiesFutures": "증권", "insurance": "보험", "OtherFinance": "기타 금융",
    "RealEstate": "부동산", "Service": "서비스",
}
JPX = "https://www.jpx.co.jp/market/indices/indices_stock_price3{}"


def _get(url: str, **params) -> bytes:
    response = requests.get(url, params=params or None, headers=HEADERS, timeout=10)
    response.raise_for_status()
    return response.content


def china(date: str) -> dict[str, float]:
    found = {}
    for line in _get("https://qt.gtimg.cn/q=" + ",".join(f"pt01{code}" for code in SHENWAN)).decode("gbk", "replace").split(";"):
        cells = line.split("~")
        if len(cells) > 32 and cells[30][:8] == date and cells[2][-6:] in SHENWAN:
            found[SHENWAN[cells[2][-6:]]] = float(cells[32])
    return found


def hong_kong(date: str) -> dict[str, float]:
    rows = json.loads(_get(
        "https://push2.eastmoney.com/api/qt/ulist.np/get", fltt=2, fields="f12,f3,f297", secids=",".join(f"124.HSCI{code}" for code in HANG_SENG),
    ))["data"]["diff"]
    return {HANG_SENG[row["f12"][4:]]: float(row["f3"]) for row in rows if str(row["f297"]) == date and row["f12"][4:] in HANG_SENG}


def japan(date: str) -> dict[str, float]:
    if _get(JPX.format(".time.txt")).decode("ascii", "replace").strip()[:8] != date:
        return {}
    rows = json.loads(_get(JPX.format(".txt")).decode("utf-8-sig"))["IndustryType"]
    return {TOPIX[key]: float(row["previousDayRatio"]) for key, row in rows.items() if key in TOPIX}


def turnover(country: str, date: str) -> list[dict]:
    """[{"label", "value"}]: what Shanghai and Shenzhen traded that day, added up from the quotes of their
    indices. Papers give it for two exchanges or for all three, and the model once put one under the
    name of the other (12/28: 1.14조 for all three, 1.13조 for the two). [] when it cannot be read."""
    if country != "중국":
        return []
    try:
        lines = [line.split("~") for line in _get("https://qt.gtimg.cn/q=sh000001,sz399001").decode("gbk", "replace").split(";")]
        amounts = [float(cells[37]) for cells in lines if len(cells) > 37 and cells[30][:8] == date.replace("-", "")]  # 만 위안
    except (requests.RequestException, ValueError, IndexError) as exc:
        print(f"[업종] {country} 거래대금 조회 실패: {type(exc).__name__}")
        return []
    return [{"label": "상해·심천 거래대금", "value": f"{sum(amounts) / 1e8:.2f}조 위안"}] if len(amounts) == 2 and min(amounts) > 0 else []


SOURCES = {"중국": china, "홍콩": hong_kong, "일본": japan}


def fetch(country: str, date: str) -> dict[str, float]:
    """{'전자': -0.97, ...} for that session (YYYY-MM-DD); {} when it cannot be read or is another day's."""
    if country not in SOURCES:
        return {}
    try:
        found = SOURCES[country](date.replace("-", ""))
    except (requests.RequestException, ValueError, KeyError, TypeError, IndexError) as exc:
        print(f"[업종] {country} 조회 실패: {type(exc).__name__}")
        return {}
    print(f"[업종] {country} {len(found)}개")
    return found
