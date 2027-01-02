"""Rules of the structured review, each with what it must stop and what it must let through."""

import contextlib
import io
import json
import re
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import requests

import gemini_reporter
from modules import asia_sectors, etf_flow, etf_holdings, material, stock_headlines, structured

NOTE = (
    "12/24 특징 종목: 일라이릴리(+1.55%)는 UBS가 2027년 최선호주로 제시하자 비만치료제 성장 기대에 상승. " + "그 밖의 이야기. " * 60
    + "마이크론(-1.41%)은 트럼프 대통령이 대중국 반도체 수출통제 법안에 서명하겠다고 밝혀 하락. 오라클(+1.88%)은 거래대금 12억 달러를 기록"
)


def review():
    section = material.new_section("미국", "2026-12-24")
    for name, change, kind, also in (
        ("나스닥 종합", 0.63, "지수", ("나스닥",)), ("일라이 릴리", 1.55, "종목", ("일라이릴리", "Eli Lilly")),
        ("마이크론 테크놀로지", -1.41, "종목", ("마이크론",)), ("오라클", 1.88, "종목", ()), ("엔비디아", 0.72, "종목", ()), ("비자", 1.51, "종목", ("Visa",)),
        ("스트래티지", 7.31, "종목", ()), ("블룸 에너지", -2.34, "종목", ()),
    ):
        material.quote(section, name, change, kind, "25,187.15" if kind == "지수" else "", also=also)
    material.source(section, "T", "마감 정리 마감 뒤 06:26", NOTE)
    material.source(section, "T", "소식 마감 뒤 06:50", "엔비디아와 오라클 신제품 공개", explains=False)
    material.source(section, "S", "종목 기사 Reuters 03:10", "Visa gains as holiday spending tops forecasts", about=["비자"])
    section["before"] = ["주요 지수:", "• 나스닥 종합 +0.63%(25,187.15)", "", "NASDAQ 거래대금 TOP10: 엔비디아(+0.72%)"]
    section["leaders"] = ["엔비디아", "블룸 에너지", "일라이 릴리"]
    return {"title": "26.12.24 미국 마감시황", "date": "2026-12-24", "sections": [section]}


def reason(names, direction, text, *sources, stated=True):
    return {"names": names, "direction": direction, "reason": text, "stated": stated, "sources": list(sources)}


def answer(**parts):
    empty = {"country": "미국", "summary": [], "flow": [], "reasons": [], "sectors": [], "figures": []}
    return {"sections": [{**empty, **parts}]}


def laid_out(whole, said):
    """The text for an answer that need not be a whole review."""
    return structured.render(structured.verify(said, whole)[0], whole)


class CheckTest(unittest.TestCase):
    def left(self, **parts):
        kept, out = structured.verify(answer(**parts), review())
        return kept[0], [item["why"] for item in out]

    def test_a_reason_the_source_gives_for_that_stock_is_kept(self):
        kept, out = self.left(reasons=[
            reason(["일라이릴리"], "up", "UBS의 2027년 최선호주 제시와 비만치료제 성장 기대", "UT1"),
            reason(["마이크론"], "down", "대중국 반도체 수출통제 법안 서명 예고에", "UT1"),
            reason(["Visa"], "up", "연말 소비 호조", "US1"),
        ])
        self.assertEqual(out, [])
        self.assertEqual([r["names"] for r in kept["reasons"]], [["일라이 릴리"], ["마이크론 테크놀로지"], ["비자"]])
        self.assertEqual(kept["reasons"][1]["reason"], "대중국 반도체 수출통제 법안 서명 예고")

    def test_what_each_rule_stops(self):
        stopped = {
            "시세표에 없는 이름": reason(["테슬라"], "up", "비만치료제 성장 기대", "UT1"),
            "방향이 시세와 다름 +1.55%": reason(["일라이 릴리"], "down", "비만치료제 성장 기대", "UT1"),
            "1% 미만 +0.72%": reason(["엔비디아"], "up", "신제품 공개", "UT1"),
            "재료 번호가 없음": reason(["오라클"], "up", "비만치료제 성장 기대", "UT9"),
            "이유로 쓸 수 없는 재료": reason(["오라클"], "up", "신제품 공개", "UT2"),
            "재료에 없는 숫자 30": reason(["일라이 릴리"], "up", "UBS의 목표가 30% 상향", "UT1"),
            "재료가 그 종목을 말하지 않음": reason(["스트래티지"], "up", "비만치료제 성장 기대", "UT1"),
            "이유가 재료의 그 종목 자리에 없음": reason(["일라이 릴리"], "up", "수출통제 법안 서명 예고", "UT1"),
        }
        for why, item in stopped.items():
            kept, out = self.left(reasons=[item])
            self.assertEqual((kept["reasons"], out), ([], [why]))

    def test_one_small_mover_does_not_cost_the_others_their_reason(self):
        """The old pattern took the reason from '엔비디아(+2.50%)와 브로드컴(+0.32%)은 …' as a whole."""
        kept, out = self.left(reasons=[reason(["엔비디아", "비자"], "up", "연말 소비 호조", "US1")])
        self.assertEqual((kept["reasons"][0]["names"], out), (["비자"], ["1% 미만 +0.72%"]))

    def test_two_headlines_may_share_the_work(self):
        """'삼전닉스' names neither stock; the other headline does."""
        section = material.new_section("한국", "2026-12-28")
        for name in ("삼성전자", "SK하이닉스", "안랩"):
            material.quote(section, name, -3.0, "종목")
        material.source(section, "N", "기사 한국경제 15:54", "美 반도체 규제 강화 우려에 코스피 2%↓…삼전닉스 동반 하락")
        material.source(section, "N", "기사 뉴스핌 15:59", "코스피, 삼성전자·SK하이닉스 약세에 2% 하락")
        material.source(section, "T", "소식 장중 10:01", "중국이 태양광 생산능력 규제를 추진한다", about=["안랩"])
        check, why = structured.Check(section, "2026-12-28"), "미국의 반도체 규제 강화 우려"
        self.assertEqual(check.reason(reason(["삼성전자", "SK하이닉스"], "down", why, "KN1", "KN2"))["names"], ["삼성전자", "SK하이닉스"])
        self.assertIsNone(check.says_so("안랩", "태양광 생산능력 규제", ["KT1"]))
        self.assertEqual(check.says_so("안랩", why, ["KN1", "KN2"]), "재료가 그 종목을 말하지 않음")

    def test_news_that_the_source_does_not_tie_to_the_price_is_no_reason(self):
        """강소형통광전 +4.61%: the article only said the offering was made smaller (12/28)."""
        kept, out = self.left(reasons=[reason(["비자"], "up", "연말 소비 호조", "US1", stated=False)])
        self.assertEqual((kept["reasons"], out), ([], ["재료가 주가와 잇지 않은 소식"]))

    def test_the_same_amount_in_another_unit(self):
        numbers = structured._source_numbers("Ares to pay about $1 billion, or $374 million; 1.13万亿; 保有率1割未満; 2조 3,400억")
        self.assertTrue({"10", "3", "7400", "3.74", "1.13", "2.3", "2.34"} <= numbers)
        self.assertFalse({"11", "100", "7.4"} & numbers)
        self.assertEqual(structured._numbers("5,290.62억 10.0% 3000개"), {"5290.62", "10", "3000"})

    def test_one_story_is_told_once(self):
        line = lambda text: {"text": text, "up": [], "down": [], "sources": ["UT1"]}
        first = "거래대금이 12억 달러로 줄고 대부분 종목이 내리며 약보합 마감"
        kept, out = self.left(summary=[line(first)], flow=[line("거래대금이 12억 달러로 줄고 대부분 종목이 하락 마감"), line("장 후반 반도체 업종 부진")])
        self.assertEqual(([f["text"] for f in kept["flow"]], out), (["장 후반 반도체 업종 부진"], ["앞 문장과 겹침"]))

    def test_a_line_that_repeats_the_reasons_is_left_out(self):
        line = lambda text: {"text": text, "up": [], "down": [], "sources": ["UT1", "US1"]}
        kept, out = self.left(flow=[line("{나스닥 종합} 상승 속 {비자} 강세"), line("{비자}와 {오라클} 강세"), line("{나스닥 종합} 상승폭 축소")],
                              reasons=[reason(["비자"], "up", "연말 소비 호조", "US1")])
        self.assertEqual(([f["text"] for f in kept["flow"]], out), (["{비자}와 {오라클} 강세", "{나스닥 종합} 상승폭 축소"], ["아래 이유와 겹침"]))

    def test_a_stock_is_explained_once(self):
        kept, out = self.left(reasons=[reason(["비자"], "up", "연말 소비 호조", "US1"), reason(["비자"], "up", "소비 지출 증가", "US1")])
        self.assertEqual((len(kept["reasons"]), out), (1, ["이미 쓴 종목"]))

    def line(self, text, up=(), down=(), sources=("UT1",)):
        kept, out = self.left(flow=[{"text": text, "up": list(up), "down": list(down), "sources": list(sources)}])
        return bool(kept["flow"]), out

    def test_sentences(self):
        self.assertEqual(self.line("{나스닥 종합} 상승 마감, {마이크론}은 하락", ["나스닥 종합"], ["마이크론"]), (True, []))
        self.assertEqual(self.line("오라클 거래대금 12억 달러 기록"), (True, []))
        self.assertEqual(self.line("오라클 거래대금 13억 달러 기록"), (False, ["재료에 없는 숫자 13"]))
        self.assertEqual(self.line("{나스닥 종합} 0.9% 상승", ["나스닥 종합"]), (False, ["재료에 없는 숫자 0.9"]))
        self.assertEqual(self.line("{테슬라} 상승"), (False, ["시세표에 없는 이름 테슬라"]))
        self.assertEqual(self.line("{나스닥 종합} 하락", down=["나스닥 종합"]), (False, ["방향이 시세와 다름 나스닥 종합(+0.63%)"]))
        self.assertEqual(self.line("소프트웨어 강세", sources=()), (False, ["재료 번호가 없음"]))

    def test_figures_must_be_in_the_source(self):
        section = material.new_section("홍콩", "2026-12-28")
        material.quote(section, "항셍", -1.38, "지수", "22,383.55")
        material.source(section, "M", "현지 기사 中金在线", "港股收评：恒科指大跌3.48%！南向資金淨賣出4.03億元")
        check = structured.Check(section, "2026-12-28")
        self.assertEqual(check.figure({"label": "항셍테크", "value": "-3.48%", "sources": ["HM1"]})["value"], "-3.48%")
        self.assertTrue(check.figure({"label": "본토 자금", "value": "-4.03억 홍콩달러", "sources": ["HM1"]}))
        self.assertIsNone(check.figure({"label": "항셍테크", "value": "-3.84%", "sources": ["HM1"]}))
        self.assertIsNone(check.figure({"label": "항셍", "value": "-3.48%", "sources": ["HM1"]}))
        self.assertEqual([x["why"] for x in check.out], ["재료에 없는 숫자 3.84"])


class RenderTest(unittest.TestCase):
    def test_code_writes_the_numbers_and_the_layout(self):
        said = answer(
            summary=[{"text": "무역휴전 기대에 {나스닥} 상승 마감.", "up": ["나스닥"], "down": [], "sources": []}],
            flow=[{"text": "{나스닥 종합}은 상승, 장 후반 {마이크론} 등 반도체는 하락", "up": ["나스닥"], "down": ["마이크론"], "sources": ["UT1"]}],
            reasons=[reason(["비자"], "up", "연말 소비 호조", "US1")],
            sectors=[{"name": name, "direction": "down", "sources": ["UT1"]} for name in ("반도체 업종", "양자컴퓨터 관련주")],  # 반도체 is told above
        )
        with contextlib.redirect_stdout(io.StringIO()):
            text, _, out, measures = structured.write(review(), said)
        self.assertEqual(out, [])
        self.assertEqual(text, "\n".join([
            "26.12.24 미국 마감시황", "", "<한 줄 평>", "- 무역휴전 기대에 나스닥 종합 상승 마감", "",
            "주요 지수:", "• 나스닥 종합 +0.63%(25,187.15)", "", "NASDAQ 거래대금 TOP10: 엔비디아(+0.72%)", "", "Daily Review",
            "• 나스닥 종합(+0.63%)은 상승, 장 후반 마이크론 테크놀로지(-1.41%) 등 반도체는 하락", "• 연말 소비 호조에 비자(+1.51%) 상승",
            "• 그 밖의 큰 움직임: 블룸 에너지(-2.34%) 하락", "• 그 밖의 업종: 양자컴퓨터 약세",
        ]))
        self.assertEqual((measures["explained"], measures["cited"]["종목 기사"]), (1, 1))

    def test_a_sector_goes_the_way_its_stocks_went(self):
        """'광통신 약세' of 코히런트 -2.10% and 루멘텀 +0.19% (12/28)."""
        sector = lambda name, *names: {"name": name, "direction": "down", "names": list(names), "sources": ["UT1"]}
        with contextlib.redirect_stdout(io.StringIO()):
            kept, out = structured.verify(answer(sectors=[sector("광통신", "마이크론", "오라클"), sector("연료전지", "블룸 에너지"), sector("크루즈", "없는 이름"), sector("항공")]), review())
        self.assertEqual([s["name"] for s in kept[0]["sectors"]], ["연료전지", "크루즈", "항공"])
        self.assertEqual([x["why"] for x in out], ["방향이 시세와 다름 오라클(+1.88%)"])

    def test_a_sector_whose_stocks_are_told_above_is_not_told_again(self):
        sector = lambda name, *names: {"name": name, "direction": "up", "names": list(names), "sources": ["UT1"]}
        text = laid_out(review(), answer(reasons=[reason(["비자"], "up", "연말 소비 호조", "US1")], sectors=[sector("결제", "Visa"), sector("가상자산", "비자", "스트래티지"), sector("항공")]))
        self.assertTrue(text.endswith("• 그 밖의 업종: 가상자산·항공 강세"))

    def test_rates_the_dollar_oil_and_data_have_a_place(self):
        """The last three reviews of the old way all had them; the first of the new way had none (12/28)."""
        whole = review()
        material.quote(whole["sections"][0], "달러인덱스", 0.35, "환율·상품", "106.43")
        material.source(whole["sections"][0], "T", "마감 정리 마감 뒤 07:00", "10년물 금리가 5.034%로 소폭 상승했습니다. 달러인덱스는 106.44, WTI는 1.29% 내린 79.89달러에 마감했습니다.")
        line = lambda text, *names: {"text": text, "up": list(names), "down": [], "sources": ["UT3"]}
        said = answer(flow=[line("장 후반 반도체 업종 부진")], macro=[line("10년물 금리는 5.034%로 소폭 상승, {달러인덱스} 강세", "달러인덱스"), line("WTI는 79.98달러로 하락")])
        with contextlib.redirect_stdout(io.StringIO()):
            kept, out = structured.verify(said, whole)
            text = structured.render(kept, whole)
        self.assertIn("Daily Review\n• 장 후반 반도체 업종 부진\n• 10년물 금리는 5.034%로 소폭 상승, 달러인덱스(+0.35%) 강세\n", text)
        self.assertEqual([(x["part"], x["why"]) for x in out], [("금리·지표", "재료에 없는 숫자 79.98")])
        fields = lambda country: structured.schema([country])["properties"]["sections"]["items"]["properties"]
        self.assertEqual([("macro" in fields(c), "names" in fields(c)["sectors"]["items"]["properties"]) for c in ("미국", "한국", "일본")], [(True, True), (False, False), (False, False)])
        self.assertIn("[macro] 금리, 달러, 유가", structured.prompt(whole))

    def test_an_index_shows_its_change_once_a_stock_every_time(self):
        line = lambda text: {"text": text, "up": [], "down": [], "sources": ["UT1"]}
        with contextlib.redirect_stdout(io.StringIO()):
            text = laid_out(review(), answer(flow=[line("{나스닥 종합} 상승 출발, {비자} 강세"), line("{나스닥 종합} 상승폭 축소, {비자} 유지")]))
        self.assertIn("• 나스닥 종합(+0.63%) 상승 출발, 비자(+1.51%) 강세\n• 나스닥 종합 상승폭 축소, 비자(+1.51%) 유지", text)

    def test_the_one_line_view_leaves_the_indices_to_the_list_below(self):
        """'S&P 500(+0.71%), 나스닥 종합(+0.63%) 상승 마감' only repeated the lines under it (decided 2026-12-28)."""
        fields = structured.schema(["미국"])["properties"]["sections"]["items"]["properties"]
        self.assertIn("result", fields["summary"]["items"]["properties"])
        self.assertNotIn("result", fields["flow"]["items"]["properties"])
        said = {"text": "무역휴전 연장에 매수세 유입, {비자} 등 소비주 강세", "result": "{나스닥 종합} 상승 마감", "up": ["나스닥 종합", "비자"], "down": [], "sources": ["UT1"]}
        with contextlib.redirect_stdout(io.StringIO()):
            text = laid_out(review(), answer(summary=[said]))
        self.assertIn("<한 줄 평>\n- 무역휴전 연장에 매수세 유입, 비자(+1.51%) 등 소비주 강세\n\n주요 지수:", text)

    def test_too_little_left_is_not_a_review(self):
        """Counted after the checks: a line that is taken out does not count, and the view alone is not enough."""
        line = lambda text: {"text": text, "up": [], "down": [], "sources": ["UT1"]}
        view, why = [line("무역휴전 연장에 매수세 유입")], reason(["일라이 릴리"], "up", "UBS의 최선호주 제시와 비만치료제 성장 기대", "UT1")
        good = answer(summary=view, flow=[line("소비주 강세")], reasons=[why])
        for parts in (
            {"reasons": [reason(["테슬라"], "up", "성장 기대", "UT1")]}, {"flow": [line("소비주 강세")], "reasons": [why]}, {"summary": view, "reasons": [why]},
            {"summary": view, "flow": [line("소비주 강세(UT1)")], "reasons": [why]},
        ):
            with self.assertRaises(ValueError), contextlib.redirect_stdout(io.StringIO()):
                structured.write(review(), answer(**parts))
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertIn("소비주 강세", structured.write(review(), good)[0])

    def test_a_saved_day_can_be_replayed(self):
        saved = json.loads(json.dumps(review(), ensure_ascii=False))
        self.assertEqual(saved, review())
        self.assertIn("UT2 [소식 마감 뒤 06:50·이유 아님] 엔비디아와", structured.prompt(saved))
        self.assertIn("{나스닥 종합}처럼", structured.prompt(saved))


class MaterialTest(unittest.TestCase):
    def test_one_stock_has_one_name(self):
        section = material.new_section("미국")
        self.assertEqual(material.quote(section, "AMD(어드밴스드 마이크로 디바이시스)", "-1.34", "종목", also=("Advanced Micro Devices, Inc", "AMD")), "AMD")
        self.assertEqual(material.quote(section, "advanced micro devices inc", 9.9, "종목"), "AMD")
        self.assertEqual(section["quotes"], {"AMD": {"change": -1.34, "kind": "종목", "level": ""}})
        self.assertIsNone(material.quote(section, "국제 금", "-", "환율·상품"))

    def test_headlines_are_kept_by_form_only(self):
        section = material.new_section("한국", "2026-12-28")
        row = lambda title, source="뉴스핌", day="2026-12-28": {"title": f"{title} - {source}", "source": source, "published_date": day}
        material.headlines(section, [
            row("삼성전자, 목표주가 하향에 약세"), row("삼성전자, 목표주가 하향에 약세"), row("어제 이야기", day="2026-12-27"), row("모르는 매체", "어떤블로그"),
        ], ["뉴스핌"], "2026-12-28")
        self.assertEqual([s["text"] for s in section["sources"].values()], ["삼성전자, 목표주가 하향에 약세"])

    def test_a_repeat_is_the_same_headline_not_the_same_stocks(self):
        gives_reason = "[특징주] 美 대중 반도체 수출통제 강화 우려에 삼성전자·SK하이닉스 동반 하락"
        self.assertFalse(stock_headlines.repeats(gives_reason, ["美 반도체 규제 강화 우려에 코스피 2%↓…삼전닉스 동반 하락"]))
        self.assertTrue(stock_headlines.repeats(gives_reason, ["美 대중 반도체 수출통제 강화 우려에 삼성전자·SK하이닉스 동반 하락"]))

    def test_copies_and_our_own_marks_do_not_go_out(self):
        section = material.new_section("한국", "2026-12-28")
        words = "외국인이 닷새째 순매도를 이어 가는 가운데 연말 배당을 노린 개인 자금이 장 막판에 몰리며 낙폭을 줄임"
        material.source(section, "T", "마감 정리", f"장중 흐름. {words}. KT10년 만의 최고가. 이하 생략")
        check = structured.Check(section, "2026-12-28")
        line = lambda text: check.line("흐름", {"text": text, "up": [], "down": [], "sources": ["KT1"]}, True)
        self.assertIsNone(line(words))
        self.assertIsNone(line("연말 배당 수요 유입(KT1)"))
        self.assertIsNone(line("시세표 기준 업종 차별화"))
        self.assertEqual([x["why"] for x in check.out], ["원문을 옮겨 적음", "내부 표시가 적힘", "내부 표시가 적힘"])
        self.assertTrue(line("연말 배당을 노린 개인 자금이 장 막판에 몰리며 낙폭 축소"))  # the same news in our own words
        self.assertTrue(line("KT10년 만의 최고가"))  # a name that only begins like a mark

    def test_korea_has_sectors_and_no_etf(self):
        doc = {"items": [{"market": "KR", "kind": "recap", "type": "recap", "segment": "after_close", "first_seen": "2026-12-28T16:44:00+09:00",
                          "text_internal": "반도체 부진에 TIGER 반도체(-3.12%), 삼성전자(-2.50%) 하락", "moves": []}], "filings": []}
        codes = {"TIGER 반도체": ("TIGER 반도체", "091230"), "삼성전자": ("삼성전자", "005930")}
        sectors = {"제약": 2.89, "보험": 0.09, "전기전자": -2.88, "건설": -3.01, "화학": 0.0}
        data = {"global_indicators": pd.DataFrame([{"종목명": "코스피", "현재가": "5139.09", "등락률(%)": "-2.05", "분류": "국내지수"}]), "investor": {}}
        with patch.object(material, "_domestic_code", side_effect=codes.get), \
                patch.object(material.stock_headlines, "fetch", return_value={}), patch.object(material, "most_traded", return_value={}), \
                patch.object(material, "korean_sectors", return_value=sectors), patch.object(material, "_listed_as", side_effect=lambda code: "stock" if code == "005930" else "etf"), \
                patch.object(material.telegram_digest, "fetch_changes", return_value={"091230": "-3.12%", "005930": "-2.72%"}):
            section = material.korea_section(data, doc, "2026-12-28")
        self.assertEqual({n: q["change"] for n, q in section["quotes"].items() if q["kind"] != "업종"}, {"코스피": -2.05, "삼성전자": -2.72})  # at the 15:30 close
        self.assertEqual(section["funds"], ["TIGER 반도체"])
        self.assertEqual(section["before"], ["주요 지수:", "• 코스피 5,139.09 (-2.05%)", "", "상승/하락 섹터", "• 상승: 제약(+2.89%), 보험(+0.09%)", "• 하락: 건설(-3.01%), 전기전자(-2.88%)"])
        check = structured.Check(section, "2026-12-28")
        line = lambda text: check.line("흐름", {"text": text, "up": [], "down": [], "sources": ["KT1"]}, True)
        self.assertTrue(line("반도체 부진에 {전기전자 업종} 약세"))
        for text in ("반도체 부진에 TIGER 반도체 하락", "레버리지 ETF 줄하락"):
            self.assertIsNone(line(text))
        self.assertEqual({x["why"] for x in check.out}, {"한국은 ETF 를 쓰지 않음"})
        self.assertEqual(section["sources"]["KT1"]["tag"], "마감 정리 마감 뒤 16:44")

    def test_the_most_traded_list_gives_names_not_changes(self):
        class Reply:
            raise_for_status = lambda self: None
            json = lambda self: {"stocks": [{"stockName": "KODEX 200", "itemCode": "069500", "stockEndType": "etf"},
                                            {"stockName": "현대차", "itemCode": "005380", "stockEndType": "stock", "fluctuationsRatio": "-5.82"}]}
        with patch.object(material.requests, "get", return_value=Reply()):
            self.assertEqual(material.most_traded(), {"현대차": "005380"})

    def test_a_move_answers_to_the_spelling_of_its_post(self):
        section = material.new_section("미국", "2026-12-24")
        material.quote(section, "오로라 카나비스", 7.9, "종목", also=("ACB",))
        doc = {"items": [{"moves": [{"name": "오로라 캐나비스", "ticker": "ACB", "dir": "up"}]}]}
        material._look_up(section, doc, None)
        self.assertEqual(section["alias"][material.plain("오로라 캐나비스")], "오로라 카나비스")

    def test_the_same_change_and_nearly_the_same_name_are_one_stock(self):
        section = material.new_section("미국", "2026-12-28")
        for name, change in (("써클 인터넷", -3.4), ("로얄 캐리비안 크루즈", -2.3), ("휴렛패커드 엔터프라이즈", -1.96), ("액손 엔터프라이스", -1.94),
                             ("씨게이트", 0.91), ("소파이 테크놀로지스", 0.41), ("보이저 테크놀로지스", 0.41)):
            material.quote(section, name, change, "종목")
        material.source(section, "T", "마감 정리", "코인은 부진. 서클인터넷(-3.40%)과 로열캐리비안(-2.30%), HP엔터(-1.96%) 하락. 시게이트(+0.19%), 보이지 테크놀로지스(+0.41%), 소파이 테크놀로지스(+0.41%) 상승")
        material.respelled(section)
        found = {name: section["alias"].get(material.plain(name)) for name in ("서클인터넷", "로열캐리비안", "HP엔터", "시게이트", "보이지 테크놀로지스")}
        self.assertEqual(found, {"서클인터넷": "써클 인터넷", "로열캐리비안": "로얄 캐리비안 크루즈",
                                 "HP엔터": "휴렛패커드 엔터프라이즈", "시게이트": None, "보이지 테크놀로지스": None})  # another change, two that fit
        self.assertIsNone(structured.Check(section, "2026-12-28").says_so("써클 인터넷", "코인 부진", ["UT1"]))

    def test_part_of_a_name_and_a_ticker_that_is_another_company(self):
        section = material.new_section("미국", "2026-12-28")
        for name, change, also in (("메타", -1.06, ()), ("마이크로소프트", -0.62, ()), ("모간스탠리", -0.42, ("MS",)), ("GM", -0.92, ()), ("마벨 테크놀로지", 0.81, ())):
            material.quote(section, name, change, "종목", also=also)
        for name in "가나다라마바":
            material.quote(section, f"{name}{name} 테크놀로지", 5.0, "종목")
        material.source(section, "T", "마감 정리", "델(-1.06%) 하락. 메타플랫폼(-1.06%)도 하락. MS(-0.62%)도 하락. GM(-0.50%) 하락. 낯선테크놀로지(+0.81%) 상승")
        material.respelled(section)
        material.not_that_ticker(section)
        self.assertEqual([section["alias"].get(n) for n in ("메타플랫폼", "ms", "gm", "낯선테크놀로지")], ["메타", None, "GM", None])

    def test_a_headline_about_one_company_is_no_reason_for_another(self):
        section = material.new_section("미국", "2026-12-28")
        for name in ("아이온큐", "리게티 컴퓨팅"):
            material.quote(section, name, -5.0, "종목")
        material.source(section, "S", "종목 기사", "IonQ Stock Slides on China Chip Law Pressure", about=["아이온큐"])
        check = structured.Check(section, "2026-12-28")
        self.assertIsNone(check.says_so("아이온큐", "수출법 압박", ["US1"]))
        self.assertTrue(check.says_so("리게티 컴퓨팅", "수출법 압박", ["US1"]))

    def test_taiwanese_names_come_from_the_official_lists(self):
        class Reply:
            raise_for_status = lambda self: None
            json = lambda self: [{"公司簡稱": "健策", "英文簡稱": "JENTECH", "CompanyAbbreviation": "穩懋", "Symbol": "WIN", "公司代號": "3653", "已發行普通股數或TDR原股發行股數": "140000000"},
                                 {"公司簡稱": "甲", "英文簡稱": ""}]
        with tempfile.TemporaryDirectory() as folder, patch.object(material, "NAMES_READ", Path(folder) / "names.json"), patch.object(material.requests, "get", return_value=Reply()):
            self.assertEqual(material.taiwan_names(), {"健策": "JENTECH", "穩懋": "WIN", "주식수:3653": "140000000"})

    def test_taiwan_section(self):
        frame = pd.DataFrame([{"종목명": "健策", "종가": "5000", "등락": "190", "거래대금": 9e9}, {"종목명": "台積電", "종가": "2110", "등락": "0", "거래대금": 8e10}])
        frame.attrs.update(taiex={"value": "37870.34", "change_pct": "-0.45", "date": "2026-12-28"}, sectors=[("광전", 0.97)], flows={"외국인": 17.1, "투신": 23.4})
        story = {"title": "健策重返5千元", "source": "工商時報", "summary": "小摩看好"}
        data = {"markets": {"대만": frame}, "global_indicators": pd.DataFrame(),
                "news": {"topics": {"taiwan_market": [{"title": "TAIEX closes lower - Reuters", "source": "Reuters", "published_date": "2026-12-28"}]}, "local": {}},
                "movers": {"대만": {"movers": [{"name": "健策", "names": ["健策"], "change": 3.95, "articles": [story]}], "market": []}}}
        trends = {}
        with patch.object(material, "taiwan_names", return_value={"健策": "JENTECH"}), patch.object(material.sector_trend, "start", return_value="나중에") as started:
            section = material.asia_section("대만", data, None, "2026-12-28", trends=trends)
        self.assertEqual((trends, started.call_args[0]), ({"대만": "나중에"}, ("대만", "2026-12-28", {"광전": 0.97})))  # read beside the next country
        self.assertEqual(started.call_args[1]["display"]("健策"), "JENTECH")
        self.assertEqual(section["before"][:3], ["주요 지수:", "• TAIEX -0.45%(37,870.34)", "• 수급: 외국인 +17.1억 대만달러, 투신 +23.4억 대만달러"])
        self.assertEqual(section["before"][-1], "거래대금 TOP10: TSMC(0.00%), JENTECH(+3.95%)")
        self.assertEqual(section["quotes"]["광전 업종"]["change"], 0.97)
        self.assertEqual(section["sources"]["WS1"]["about"], ["JENTECH"])
        self.assertEqual(section["sources"]["WN1"]["text"], "TAIEX closes lower")
        self.assertIn("<이미 실리는 줄> TAIEX -0.45%(37,870.34) / 수급: 외국인", structured.prompt({"title": "t", "sections": [section]}))

    def test_today_asks_for_the_last_day(self):
        today, before = datetime.now(stock_headlines.KST).replace(tzinfo=None), datetime(2026, 12, 1)
        self.assertEqual(stock_headlines.queries(["안랩"], today, "한국"), ['"안랩" 특징주 when:1d', '"안랩" when:1d'])
        self.assertIn("after:2026-12-01 before:2026-12-03", stock_headlines.queries(["안랩"], before, "한국")[0])

    def test_company_names_in_headlines(self):
        self.assertEqual(stock_headlines.spellings("Micron Technology Inc", "MU"), ["Micron Technology", "Micron", "MU"])
        self.assertEqual(stock_headlines.spellings("Visa Inc Class A", "V"), ["Visa"])
        self.assertEqual(stock_headlines.spellings("MP Materials Corp", "MP"), ["MP Materials", "MP"])
        self.assertEqual(stock_headlines.spellings("KH바텍", ""), ["KH바텍"])
        self.assertTrue(stock_headlines.names_it("SpaceX wins contract", ["Space Exploration", "Space"]))
        self.assertFalse(stock_headlines.names_it("Aerospace shares gain", ["Space"]))
        self.assertFalse(stock_headlines.names_it("How it must mumble", ["MU"]))


class FormatTest(unittest.TestCase):
    """Only the one-line view and the Daily Review are new. Indices, sectors, flows, TOP10 and the ETF
    table stay as the reviews have always shown them (decided 2026-12-28)."""

    HEADS = {
        "미국": ["<한 줄 평>", "주요 지수:", "상승/하락 섹터", "NASDAQ 거래대금 TOP10", "NYSE 거래대금 TOP10", "ETF 흐름", "Daily Review"],
        "중국": ["[중국]", "<한 줄 평>", "주요 지수:", "상승/하락 섹터", "상해 거래대금 TOP10", "심천 거래대금 TOP10", "Daily Review"],
        "대만": ["[대만]", "<한 줄 평>", "주요 지수:", "상승/하락 섹터", "거래대금 TOP10", "Daily Review"],
    }

    def heads(self, text):
        marks = {h for heads in self.HEADS.values() for h in heads}
        return [next(m for m in sorted(marks, key=len, reverse=True) if line.startswith(m)) for line in text.splitlines() if any(line.startswith(m) for m in marks)]

    def text(self, sections):
        parts = [{"country": s["country"], "flow": [], "reasons": [], "sectors": [{"name": "희토류", "up": True, "sources": []}], "figures": [{"label": "과창50", "value": "-1.83%", "sources": []}] if s["country"] == "중국" else [],
                  "summary": [{"text": "첫 문장", "sources": []}, {"text": "둘째 문장", "sources": []}]} for s in sections]
        return structured.render(parts, {"title": "26.12.28 시황", "date": "2026-12-28", "sections": sections})

    def test_us(self):
        row = lambda name, change, value, symbol: {"종목명": name, "심볼": symbol, "영문명": "", "등락률": change, "거래대금": value}
        nasdaq = pd.DataFrame([row("엔비디아", 0.72, 9e9, "NVDA"), row("AMD(어드밴스드 마이크로 디바이시스)", -1.34, 8e9, "AMD")])
        index = lambda name, change, level, kind="해외지수(미국)", code="": {"종목명": name, "코드": code, "현재가": level, "전일대비": "", "등락률(%)": change, "분류": kind}
        funds = [etf_flow.Fund(code, 1.2 - i / 5, 5e8, 1e9) for i, code in enumerate((*material.SECTOR_FUNDS, "IBIT.O", "UNG"))]
        table = f"{etf_flow.HEADING}\n• 전체: 상승 6 · 하락 6(조기 폐장)"
        data = {"global_indicators": pd.DataFrame([index("S&P 500", "+0.71", "7430.93"), index("나스닥 종합", "+0.63", "25187.15"), index("다우존스", "+0.86", "50539.15"),
                                                   index("VIX", "-5.48", "14.82", "시장지표"), index("일본 JPY", "-0.51", "823.45", "환율", "FX_JPYKRW"),
                                                   index("달러인덱스", "-0.24", "106.11", "환율", ".DXY")]), "stock_nasdaq": nasdaq, "stock_nyse": nasdaq.head(1), "etf_funds": funds, "etf_flow": table}
        quotes = type("Q", (), {"index": lambda self, name: -0.9, "stock": lambda self, name: None})()
        with patch.object(material.stock_headlines, "fetch", return_value={}), patch.object(material.etf_holdings, "fetch", return_value={"XLK": [["NVDA", 15.0], ["AMD", 4.0]]}):
            section = material.us_section(data, None, "2026-12-24", quotes)
        self.assertEqual(section["before"][:9], [
            "주요 지수:", "• S&P 500 +0.71%(7,430.93)", "• 나스닥 종합 +0.63%(25,187.15)", "• 다우존스 +0.86%(50,539.15)", "• VIX -5.48%(14.82)", "",
            "상승/하락 섹터", "• 상승: 기술(+1.20%), 커뮤니케이션(+1.00%), 경기소비재(+0.80%), 필수소비재(+0.60%)", "• 하락: 에너지(-0.80%), 유틸리티(-0.60%), 소재(-0.40%), 산업재(-0.20%)",
        ])
        self.assertEqual(section["before"][10], "NASDAQ 거래대금 TOP10: 엔비디아(+0.72%), AMD(어드밴스드 마이크로 디바이시스)(-1.34%)")
        self.assertIn("필라델피아 반도체지수", section["quotes"])  # the text may use it; the list keeps its four
        self.assertEqual([n for n, q in section["quotes"].items() if q["kind"] == "환율·상품"], ["달러인덱스"])  # not the yen in won
        text = self.text([section])
        self.assertEqual(self.heads(text), self.HEADS["미국"])
        self.assertEqual(text.splitlines()[-2:], ["• [기술 XLK +1.20%, 거래대금 0.5배] 구성 종목 엔비디아(+0.72%) 상승", "• 그 밖의 업종: 희토류 강세"])

    def test_china_and_taiwan(self):
        indicators = pd.DataFrame([{"종목명": n, "코드": "", "현재가": level, "전일대비": "", "등락률(%)": change, "분류": "해외지수(중국)"} for n, change, level in
                                   (("상해종합", "-0.11", "3553.67"), ("심천종합", "-0.42", "1953.23"), ("CSI300", "-0.07", "3899.96"))])
        frame = pd.DataFrame([{"종목명": "한무기", "심볼": "688256", "영문명": "", "등락률": -1.64, "거래대금": 5.0}])
        turnover = [{"label": "상해·심천 거래대금", "value": "1.13조 위안"}]
        with patch.object(material.asia_sectors, "fetch", return_value={"전자": -0.97, "은행": 0.2}), patch.object(material.asia_sectors, "turnover", return_value=turnover):
            china = material.asia_section("중국", {"global_indicators": indicators, "markets": {"상해(후강통)": frame, "심천(선강통)": frame}}, None, "2026-12-28")
        listed = pd.DataFrame([{"종목명": "台積電", "종가": "2110", "등락": "0", "거래대금": 8e10}])
        listed.attrs.update(taiex={"value": "38040.02", "change_pct": "2.06", "date": "2026-12-28"}, flows={"외국인": 253.0, "투신": -27.1, "3대 법인 합계": 246.6})
        with patch.object(material, "taiwan_names", return_value={}):
            listed.attrs["sectors"] = [("광전", 0.97), ("반도체", -0.34)]
            taiwan = material.asia_section("대만", {"global_indicators": pd.DataFrame(), "markets": {"대만": listed}}, None, "2026-12-28")
        text = self.text([china, taiwan])
        self.assertEqual(self.heads(text), self.HEADS["중국"] + self.HEADS["대만"])
        self.assertIn("\n[중국]\n<한 줄 평>\n- 첫 문장\n- 둘째 문장\n\n주요 지수:\n• 상해종합 -0.11%(3,553.67) | 심천종합 -0.42%(1,953.23) | CSI300 -0.07%(3,899.96)\n• 과창50 -1.83% | 상해·심천 거래대금 1.13조 위안\n\n"
                      "상승/하락 섹터\n• 상승: 은행(+0.20%)\n• 하락: 전자(-0.97%)\n\n상해 거래대금 TOP10: 한무기(-1.64%)\n심천 거래대금 TOP10: 한무기(-1.64%)\n\nDaily Review\n", text)
        self.assertIn("• TAIEX +2.06%(38,040.02)\n• 수급: 외국인 +253.0억 대만달러, 투신 -27.1억 대만달러(3대 법인 합계 +246.6억 대만달러)\n\n상승/하락 섹터\n• 상승: 광전(+0.97%)\n• 하락: 반도체(-0.34%)\n\n거래대금 TOP10: TSMC(0.00%)", text)


class ThemeTest(unittest.TestCase):
    """The US stock review is built around the ETFs at the top and bottom (decided 2026-12-28)."""

    def test_only_returns_choose_and_bonds_never_do(self):
        fund = lambda code, change, times: etf_flow.Fund(code, change, times * 1e9, 1e9)
        funds = [fund("IBIT.O", 5.4, 0.8), fund("BOTZ.O", 1.8, 0.5), fund("IGV", 1.2, 0.2), fund("XLF", 1.0, 0.6), fund("SMH.O", -0.7, 0.5), fund("DRAM.K", -1.3, 0.3),
                 fund("EWZ", -0.6, 0.1), fund("UNG", -2.1, 0.5), fund("USO", -1.0, 3.0), fund("TLT.O", 9.0, 9.0), fund("GDX", 0.7, 2.0)]
        self.assertEqual([(f.symbol, why) for f, why in etf_flow.leading(funds)], [
            ("IBIT", "수익률 상위"), ("BOTZ", "수익률 상위"), ("IGV", "수익률 상위"), ("XLF", "수익률 상위"), ("GDX", "수익률 상위"), ("DRAM", "수익률 하위"), ("SMH", "수익률 하위"), ("EWZ", "수익률 하위"),
        ])
        self.assertEqual([f.symbol for f, _ in etf_flow.leading(funds[:4])], ["IBIT", "BOTZ", "IGV", "XLF"])  # nothing twice when few were read

    def section(self):
        section = review()["sections"][0]
        for name, change, kind in (("비트코인 ETF", 5.36, "ETF"), ("소프트웨어 ETF", 1.25, "ETF"), ("메모리 ETF", -1.27, "ETF"), ("바이오 ETF", 0.4, "ETF"),
                                   ("세일즈포스", 1.87, "종목"), ("팔란티어", 0.16, "종목"), ("서비스나우", -2.1, "종목"), ("마이크로소프트", 1.4, "종목")):
            material.quote(section, name, change, kind)
        theme = lambda name, symbol, times, *members: {"name": f"{name} ETF", "label": f"{name} {symbol}", "times": times, "why": "수익률 상위", "members": [list(m) for m in members]}
        section["themes"] = [theme("비트코인", "IBIT", 0.8), theme("소프트웨어", "IGV", 0.2, ("팔란티어", 9.0), ("마이크로소프트", 8.6), ("오라클", 6.7), ("세일즈포스", 4.0), ("서비스나우", 4.0)),
                             theme("메모리", "DRAM", None, ("마이크론 테크놀로지", 20.0))]
        section["leaders"] = ["엔비디아", "비자"]
        return section

    def daily(self, *reasons):
        whole = {"title": "t", "date": "2026-12-24", "sections": [self.section()]}
        with contextlib.redirect_stdout(io.StringIO()):
            text = laid_out(whole, answer(reasons=list(reasons)))
        return text.split("Daily Review\n")[1].splitlines()

    def test_reasons_are_grouped_under_their_etf(self):
        lines = self.daily(
            {**reason(["마이크론"], "down", "대중국 반도체 수출통제 법안 서명 예고", "UT1"), "theme": "메모리 ETF"},
            {**reason(["일라이 릴리"], "up", "UBS의 2027년 최선호주 제시", "UT1"), "theme": "바이오 ETF"},
            {**reason(["비자"], "up", "연말 소비 호조", "US1"), "theme": "없는 이름"},
            {**reason(["비트코인 ETF"], "up", "현물 가격의 4만 9천 달러 상회", "UT2"), "theme": "비트코인 ETF"},
        )
        # the source of the bitcoin line cannot explain today, and its number is in no source: nothing is said for it
        self.assertEqual(lines[0], "• [소프트웨어 IGV +1.25%, 거래대금 0.2배] 구성 종목 오라클(+1.88%), 마이크로소프트(+1.40%), 세일즈포스(+1.87%) 상승")
        self.assertEqual(lines[1], "• [메모리 DRAM -1.27%] 대중국 반도체 수출통제 법안 서명 예고에 마이크론 테크놀로지(-1.41%) 하락")
        self.assertEqual(lines[2:4], ["• 연말 소비 호조에 비자(+1.51%) 상승", "• UBS의 2027년 최선호주 제시에 일라이 릴리(+1.55%) 상승"])  # TOP10 first

    def test_a_stock_goes_to_the_first_leading_etf_that_holds_it(self):
        lines = self.daily({**reason(["오라클"], "up", "거래대금 12억 달러 기록", "UT1"), "theme": ""})
        self.assertEqual(lines[0], "• [소프트웨어 IGV +1.25%, 거래대금 0.2배] 거래대금 12억 달러 기록에 오라클(+1.88%) 상승")

    def test_two_at_each_end_and_an_empty_one_gives_way(self):
        """Two and no longer three (decided 2026-12-29)."""
        section = self.section()
        for name, change in (("인도 ETF", 3.0), ("은행 ETF", 1.0), ("우주 ETF", 0.9)):
            material.quote(section, name, change, "ETF")
        theme = lambda name, *members: {"name": f"{name} ETF", "label": name, "times": None, "why": "수익률 상위", "members": [list(m) for m in members]}
        section["themes"] = [theme("비트코인", ("비자", 9.0)), theme("인도"), theme("소프트웨어", ("오라클", 6.7)), theme("은행", ("세일즈포스", 5.0)), theme("우주", ("일라이 릴리", 5.0))]
        item = {"names": ["일라이 릴리"], "up": True, "reason": "UBS의 최선호주 제시", "sources": [], "theme": "우주 ETF"}
        lines = structured._by_theme(section, {"reasons": [item]})
        # one with a reason comes before one that only lists its stocks; the order by return stays
        self.assertEqual(lines, ["• [비트코인 +5.36%] 구성 종목 비자(+1.51%) 상승", "• [우주 +0.90%] UBS의 최선호주 제시에 일라이 릴리(+1.55%) 상승"])
        shown = structured._by_theme(section, {"reasons": [item | {"theme": ""}]})
        self.assertEqual([line.split("]")[0] for line in shown[:2]], ["• [비트코인 +5.36%", "• [소프트웨어 +1.25%"])
        self.assertEqual(shown[2:], ["• UBS의 최선호주 제시에 일라이 릴리(+1.55%) 상승"])
        section["themes"] += [theme("메모리", ("마이크론 테크놀로지", 9.0)) | {"why": "수익률 하위"}]
        self.assertEqual(len(structured._by_theme(section, {"reasons": []})), 3)  # each end is counted by itself

    def test_a_reason_without_room_is_on_record(self):
        """아이온큐 -4.67% and 카니발 -1.93% went missing without a word (12/28)."""
        reasons = [{**reason(["비자"], "up", "연말 소비 호조", "US1"), "theme": ""}, {**reason(["일라이 릴리"], "up", "UBS의 2027년 최선호주 제시", "UT1"), "theme": ""}]
        whole = {"title": "t", "date": "2026-12-24", "sections": [self.section()]}
        with patch.object(structured, "OTHERS", 1):
            kept, out = structured.verify(answer(reasons=reasons), whole)
        self.assertEqual(([r["names"] for r in kept[0]["reasons"]], [(x["why"], x["what"]) for x in out]),
                         ([["비자"]], [("자리가 모자람", "일라이 릴리: UBS의 2027년 최선호주 제시")]))
        self.assertEqual(structured.measure(kept, out, whole)["explained"], 1)

    def test_a_rising_stock_is_not_put_under_a_falling_etf(self):
        lines = self.daily({**reason(["일라이 릴리"], "up", "UBS의 2027년 최선호주 제시", "UT1"), "theme": "메모리 ETF"})
        self.assertIn("• [메모리 DRAM -1.27%] 구성 종목 마이크론 테크놀로지(-1.41%) 하락", lines)
        self.assertIn("• UBS의 2027년 최선호주 제시에 일라이 릴리(+1.55%) 상승", lines)

    def test_holdings_survive_a_failed_read(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(etf_holdings, "KEPT", Path(folder) / "logs" / "h.json"), contextlib.redirect_stdout(io.StringIO()):
            with patch.object(etf_holdings, "_session", return_value=(None, "")), patch.object(etf_holdings, "_read", side_effect=lambda s, c, symbol: [["MSFT", 8.6]] if symbol == "IGV" else []):
                self.assertEqual(etf_holdings.fetch(["IGV", "IBIT"]), {"IGV": [["MSFT", 8.6]]})
            with patch.object(etf_holdings, "_session", side_effect=requests.ConnectionError):
                self.assertEqual(etf_holdings.fetch(["IGV", "BOTZ"]), {"IGV": [["MSFT", 8.6]]})


class AsiaTest(unittest.TestCase):
    """What the first real answers for Asia showed (12/29), each with what must still pass."""

    def section(self):
        section = material.new_section("일본", "2026-12-28")
        for name, change, line in (("큰전자", -3.24, "반도체"), ("큰은행", 1.09, "은행"), ("작은제약", -14.99, "제약"), ("낯선기계", 6.9, "석유장비"), ("조용한곳", 2.5, "")):
            material.quote(section, name, change, "종목", industry=line)
        material.quote(section, "반도체 업종", -0.34, "업종", also=("반도체",))
        material.source(section, "S", "종목 기사", "半導体規制への懸念 売買代金は5.1兆円 1.14조 1.13조 919억 77 3,300", about=["큰전자", "낯선기계"])
        section |= {"before": ["주요 지수:", "• 지수 -0.49%"], "leaders": ["큰전자", "큰은행"], "top": ["큰전자", "큰은행"]}
        return section

    def answer(self, **parts):
        return {"sections": [{"country": "일본", "summary": [], "flow": [], "reasons": [], "sectors": [], "figures": []} | parts]}

    def why(self, name, up, text="신제품 공개", event="신제품·기술·임상"):
        return {"names": [name], "direction": "up" if up else "down", "reason": text, "stated": True, "event": event, "sources": ["JS1"]}

    def lay(self, **parts):
        whole = {"title": "t", "date": "2026-12-28", "sections": [self.section()]}
        kept, out = structured.verify(self.answer(**parts), whole)
        return structured.render(kept, whole).split("Daily Review\n")[1].splitlines(), [x["why"] for x in out]

    def test_the_most_traded_come_first_then_the_largest_moves(self):
        lines, _ = self.lay(reasons=[self.why("조용한곳", True), self.why("작은제약", False), self.why("큰은행", True), self.why("낯선기계", True), self.why("큰전자", False)])
        self.assertEqual([re.search(r"에 (\S+)\(", line)[1] for line in lines[:5]], ["큰전자", "큰은행", "작은제약", "낯선기계", "조용한곳"])

    def test_the_market_and_the_stocks_stand_apart(self):
        flow = {"text": "수출규제 우려에 {큰전자}와 {반도체 업종} 약세", "up": [], "down": [], "sources": ["JS1"]}
        lines, _ = self.lay(flow=[flow], reasons=[self.why("큰전자", False)], sectors=[{"name": n, "direction": "down", "sources": ["JS1"]} for n in ("태양광", "수출규제")])
        self.assertEqual(lines[:4], ["• 수출규제 우려에 큰전자와 반도체 업종(-0.34%) 약세", "", "특징 종목", "• 신제품 공개에 큰전자(-3.24%) 하락"])
        self.assertEqual(lines[-1], "• 그 밖의 업종: 태양광 약세")  # the other one is told above
        self.assertNotIn("특징 종목", self.lay(reasons=[self.why("큰전자", False)])[0])  # nothing to set it apart from

    def test_an_amount_shown_above_is_not_said_again(self):
        figures = [{"label": "시장 전체 거래대금", "value": "1.14조 엔", "sources": ["JS1"]}]
        line = lambda text: {"text": text, "up": [], "down": [], "sources": ["JS1"]}
        lines, why = self.lay(figures=figures, flow=[line("거래대금 1.13조 엔으로 위축"), line("규제 우려에 자금 1.14조 엔 이탈"), line("3,300개 종목 하락, 투자 919억 엔 계획에 설비주 강세")])
        self.assertEqual(why, ["위에 실린 금액을 되풀이"] * 2)
        self.assertEqual(lines[0], "• 3,300개 종목 하락, 투자 919억 엔 계획에 설비주 강세")

    def test_turnover_added_up_by_the_code_stands_alone(self):
        whole = {"title": "t", "date": "2026-12-28", "sections": [self.section() | {"figures": [{"label": "상해·심천 거래대금", "value": "1.13조 위안"}]}]}
        line = lambda text: {"text": text, "up": [], "down": [], "sources": ["JS1"]}
        kept, out = structured.verify(self.answer(
            figures=[{"label": "시장 전체 거래대금", "value": "1.14조 위안", "sources": ["JS1"]}, {"label": "시험지수", "value": "77", "sources": ["JS1"]}],
            flow=[line("거래대금 1.14조 위안으로 위축"), line("규제 우려에 설비주 약세")],
        ), whole)
        text = structured.render(kept, whole)
        self.assertIn("• 지수 -0.49%\n• 시험지수 77 | 상해·심천 거래대금 1.13조 위안\n", text)
        self.assertNotIn("1.14", text)
        self.assertIn("상해·심천 거래대금 1.13조 위안", structured.prompt(whole).split("\n<이미 실리는 줄>")[1].split("\n")[0])

    def test_a_reason_needs_something_that_happened(self):
        lines, why = self.lay(reasons=[self.why("큰전자", False, "관련주 동반 약세", "없음"), self.why("큰은행", True)])
        self.assertEqual((why, len([x for x in lines if x.startswith("•") and "신제품" in x])), (["구체적인 일이 없음"], 1))

    def test_two_companies_with_reasons_of_their_own_are_not_one_reason(self):
        section = self.section()
        material.source(section, "S", "종목 기사", "A", about=["큰은행"])       # JS2
        material.source(section, "S", "종목 기사", "B", about=["낯선기계"])     # JS3
        material.source(section, "S", "종목 기사", "C", about=["큰은행", "낯선기계"])  # JS4
        material.source(section, "R", "종목 기사", "both, unnamed")            # JR1
        for sources, whole in ((["JS2", "JS3"], False), (["JS2", "JS3", "JR1"], True), (["JS2"], True), (["JS2", "JS3", "JS4"], True)):
            check = structured.Check(section, "2026-12-28")
            names = ["큰은행", "낯선기계"]
            self.assertEqual(bool(check.reason(self.why("큰은행", True) | {"names": names, "sources": sources})), whole, sources)

    def test_numbers_as_each_language_writes_them(self):
        numbers = structured._source_numbers("保有割合が９．２２％から１０．２％に、10－12月期の目標。盤中震盪逾千點。7-9月期、第3四半期、３０億円")
        self.assertLessEqual({"9.22", "10.2", "4", "1000", "3", "30"}, numbers)
        self.assertEqual({"1000", "100", "10000"} & structured._source_numbers("2千点、百貨店、千葉、万科、3万人、2027年1月期"), set())
        self.assertIn("2000", structured._source_numbers("2千点"))
        section = self.section()
        material.source(section, "R", "종목 기사", "上限を６９万４０００株、または１０億円")
        new = structured.Check(section, "2026-12-28").new_numbers
        self.assertEqual(new("최대 69만4천 주·10억 엔 매입", ["JR1"]), set())
        self.assertTrue(new("최대 69만5천 주 매입", ["JR1"]))
        material.source(section, "R", "종목 기사", "Bitcoin rose above $49,000")
        new = structured.Check(section, "2026-12-28").new_numbers
        self.assertEqual(new("비트코인 4만 9천 달러 상회", ["JR2"]), set())
        self.assertTrue(new("비트코인 5만 9천 달러 상회", ["JR2"]))
        figure = structured.Check(section, "2026-12-28").figure
        self.assertEqual([figure({"label": label, "value": "-919억 엔", "sources": ["JS1"]})["value"] for label in ("본토 자금 순매도", "본토 자금 순매수")], ["919억 엔", "-919억 엔"])

    def test_only_asia_is_asked_for_more(self):
        asia = structured.prompt({"title": "t", "sections": [self.section()]})
        for part in ("[아시아에서 더 지킬 것]", "私有化=비공개화", "小汽車·乘用车=승용차", "工业母机·工業母機=공작기계", "큰전자 -3.24% [반도체]", "낯선기계 +6.90% [석유장비]"):
            self.assertIn(part, asia)
        self.assertIn("작은제약 -14.99% |", asia)  # no story names it, so its line of business is not needed
        us, fields = structured.prompt(review()), lambda c: structured.schema([c])["properties"]["sections"]["items"]["properties"]["reasons"]["items"]["properties"]
        self.assertNotIn("아시아", us)
        self.assertEqual([("event" in fields(c)) for c in ("미국", "한국", "일본")], [False, False, True])


class SectorTest(unittest.TestCase):
    def test_another_days_sectors_are_never_used(self):
        def reply(url, **_):
            if "gtimg" in url:
                row = lambda code, day, change: "v=" + "~".join(["1", "电子", f"01{code}"] + ["0"] * 27 + [f"{day}150004", "0", change, ""])
                return ";".join([row("801080", "20261228", "-0.97"), row("801780", "20261225", "0.20")]).encode("gbk")
            if "eastmoney" in url:
                return json.dumps({"data": {"diff": [{"f12": "HSCIIT", "f3": -3.25, "f297": 20261228}, {"f12": "HSCIFN", "f3": -0.51, "f297": 20261225}]}}).encode()
            return b"202612281659" if url.endswith(".time.txt") else json.dumps({"IndustryType": {"bank": {"previousDayRatio": "1.17"}, "new": {"previousDayRatio": "9"}}}).encode()

        with patch.object(asia_sectors, "_get", side_effect=reply), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual({c: asia_sectors.fetch(c, "2026-12-28") for c in ("중국", "홍콩", "일본", "대만")}, {"중국": {"전자": -0.97}, "홍콩": {"정보기술": -3.25}, "일본": {"은행": 1.17}, "대만": {}})
            self.assertEqual(asia_sectors.fetch("일본", "2026-12-29"), {})
        with patch.object(asia_sectors, "_get", side_effect=requests.ConnectionError), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(asia_sectors.fetch("일본", "2026-12-28"), {})
            self.assertEqual(asia_sectors.turnover("중국", "2026-12-28"), [])

    def test_turnover_is_the_two_exchanges_of_that_day(self):
        row = lambda day, amount: "~".join(["v", "指数", "000001"] + ["0"] * 27 + [f"{day}161427"] + ["0"] * 6 + [amount, "0"])
        for days, shown in ((("20261228", "20261228"), [{"label": "상해·심천 거래대금", "value": "1.13조 위안"}]), (("20261228", "20261225"), [])):
            with patch.object(asia_sectors, "_get", return_value=";".join(map(row, days, ("52052846", "61408272"))).encode("gbk")):
                self.assertEqual(asia_sectors.turnover("중국", "2026-12-28"), shown)
                self.assertEqual(asia_sectors.turnover("홍콩", "2026-12-28"), [])


class ModelTest(unittest.TestCase):
    def test_json_is_asked_for_and_read(self):
        reply = {"candidates": [{"content": {"parts": [{"thought": True, "text": "생각"}, {"text": '{"sec'}, {"text": 'tions": []}'}]}}]}
        with patch.object(gemini_reporter, "GEMINI_API_KEY", "x"), patch.object(gemini_reporter, "_request_gemini", return_value=reply) as asked, \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(gemini_reporter.generate_json("질문", structured.schema(["미국"])), {"sections": []})
        config = asked.call_args[0][0]["generationConfig"]
        self.assertEqual(config["responseMimeType"], "application/json")
        self.assertIn("maxOutputTokens", config)


if __name__ == "__main__":
    unittest.main()
