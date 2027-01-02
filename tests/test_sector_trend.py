import json
import os
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

import requests

from modules import etf_flow, material, structured
from modules import sector_trend as st
from modules.material import new_section, quote, sector_lines

DAY = "2026-12-30"


class TestCase(unittest.TestCase):
    def setUp(self):
        st._markets.clear()  # what one test has read must not serve another


def days(count, end=DAY):
    """That many weekdays, the last one end."""
    found, at = [], date.fromisoformat(end)
    while len(found) < count:
        if at.weekday() < 5:
            found.append(at.isoformat())
        at -= timedelta(days=1)
    return found[::-1]


def year(*last, count=250, level=100.0):
    """A flat year that ends with these closes."""
    return list(zip(days(count), [level] * (count - len(last)) + list(last)))


def stock(name, industry, closes, worth=1e13, **more):
    return st.Stock(f"{name}.KS", name, industry, worth, closes=closes, **more)


class YearTest(TestCase):
    def test_the_same_day_of_the_month_before(self):
        for day, before in (("2026-12-30", "2026-11-30"), ("2026-12-31", "2026-11-30"), ("2027-01-04", "2026-12-04"), ("2027-03-31", "2027-02-28")):
            self.assertEqual(st.month_before(day), before)

    def test_a_month_starts_from_the_last_close_before_it(self):
        closes = [("2026-11-27", 50.0), ("2026-12-01", 80.0), (DAY, 100.0)]  # 11/30 is missing
        self.assertAlmostEqual(st.gain(closes, DAY), 100.0)
        self.assertIsNone(st.gain(closes[1:], DAY))  # listed since
        self.assertIsNone(st.gain(closes, "2026-12-31"))  # did not trade that day

    def test_a_high_is_above_every_close_of_the_year(self):
        self.assertTrue(st.at_high(year(101.0), DAY))
        self.assertFalse(st.at_high(year(101.0, 101.0), DAY))  # the same price again
        self.assertFalse(st.at_high(year(103.0, 102.0), DAY))
        self.assertFalse(st.at_high(year(101.0), "2026-12-31"))  # another day's
        self.assertFalse(st.at_high(year(101.0, count=60), DAY))  # listed three months ago
        older = [("2025-12-29", 500.0), *year(101.0, count=200)]
        self.assertTrue(st.at_high(older, DAY))  # more than 52 weeks ago

    def test_a_low_is_below_every_close_of_the_year(self):
        self.assertTrue(st.at_low(year(99.0), DAY))
        self.assertFalse(st.at_low(year(99.0, 99.0), DAY))
        self.assertFalse(st.at_low(year(97.0, 98.0), DAY))
        self.assertFalse(st.at_low(year(99.0, count=60), DAY))


class StockTest(TestCase):
    def test_the_last_price_stands_for_the_closing_auction(self):
        zone = timezone(timedelta(hours=8))
        at = lambda day, hour: int(datetime(2026, 12, day, hour, tzinfo=zone).timestamp())
        chart = {"meta": {"gmtoffset": 28800, "regularMarketPrice": 10.74, "regularMarketTime": at(31, 12)}, "timestamp": [at(30, 9), at(31, 9)],
                 "indicators": {"quote": [{"close": [10.67, 10.70]}]}}
        self.assertEqual(st.read_chart(chart), [("2026-12-30", 10.67), ("2026-12-31", 10.74)])
        late = {**chart, "timestamp": [at(30, 9)], "indicators": {"quote": [{"close": [10.67]}]}}
        self.assertEqual(st.read_chart(late)[-1], ("2026-12-31", 10.74))
        chart["meta"]["regularMarketTime"] = at(29, 12)  # an older price does not replace a later close
        self.assertEqual(st.read_chart(chart)[-1], ("2026-12-31", 10.70))

    def test_one_company_has_one_symbol(self):
        self.assertEqual([st._symbol("HONG_KONG", c) for c in ("00700", "80700", "04338", "09988", "")], ["0700.HK", None, None, "9988.HK", None])
        self.assertEqual([st._symbol("NYSE", "BRK.B"), st._symbol("TOKYO", "285A"), st._symbol("SHANGHAI", "600519")], ["BRK-B", "285A.T", "600519.SS"])

    def test_two_shares_of_a_company_are_one_stock(self):
        row = lambda symbol, name: {"stockEndType": "stock", "symbolCode": symbol, "stockName": name, "marketValueRaw": "5", "fluctuationsRatioRaw": "1.5", "localTradedAt": "2026-12-30T16:00:00-05:00",
                                    "industryCodeType": {"code": "57201030", "industryGroupKor": "온라인 서비스"}}

        class Reply:
            @staticmethod
            def json():
                return {"stocks": [row("GOOGL", "알파벳 Class A"), row("GOOG", "알파벳 Class C")]}

        with patch.object(st, "_get", return_value=Reply), patch.dict(st.PAGES, {"미국": {"NASDAQ": 1}}):
            found = st.largest("미국")
        self.assertEqual([(s.symbol, s.name, s.industry, s.change, s.traded) for s in found], [("GOOGL", "알파벳", "인터넷", 1.5, DAY)])

    def test_a_split_the_closes_do_not_know_is_no_high_and_no_low(self):
        one = lambda name, closes, **more: st.Stock(name, name, "", 1.0, closes=closes, **more)
        plain = [one(f"평범{i}", year()) for i in range(5)]
        gap = year(129.0, 166.0)  # two days of +29%, the first of which is missing
        del gap[-2]
        stocks = plain + [one("병합", year(1000.0, 1010.0)), one("분할", year(20.0, 20.5)), one("상한가", year(129.0)), one("빠진 날", gap)]
        self.assertEqual([s.name for s in st.sound(stocks, "한국")][5:], ["상한가", "빠진 날"])
        today = [one("오늘 분할", year(60.0), change=0.5, traded=DAY), one("배당락", year(97.0), change=-0.2, traded=DAY), one("다른 날 목록", year(60.0), change=0.5, traded="2026-12-31")]
        self.assertEqual([s.name for s in st.sound(plain + today, "미국")][5:], ["배당락", "다른 날 목록"])  # the exchange's list knows of a split of its own day

    def test_a_weekly_list_weighs_by_the_days_close(self):
        class Reply:
            @staticmethod
            def json():
                return {"spark": {"result": [{"symbol": "A", "response": ["A"]}]}}

        with patch.object(st, "_get", return_value=Reply), patch.object(st, "read_chart", return_value=year(110.0)):
            self.assertEqual(st.add_closes([st.Stock("A", "가", "", 1.0, shares=10)], DAY)[0].worth, 1100.0)

    def test_taiwan_counts_its_own_shares_only(self):
        listed = {"2330": ("台積電", "1,000.0", "10.0"), "910322": ("康師傅-DR", "50.0", "1.0"), "1101": ("台泥", "--", ""), "9999": ("無", "10.0", "0.0")}
        found = st.taiwanese(listed, {"2330": 2e10, "910322": 5e9, "1101": 7e9}, lambda name: "반도체")
        self.assertEqual([(s.symbol, s.worth, round(s.change, 2), s.shares) for s in found], [("2330.TW", 2e13, 1.01, 2e10)])

    def test_korea_reads_the_exchanges_own_closes(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {"KOREA_CLOSES_DIR": folder}):
            self.assertEqual(st.korean_official(DAY), [])  # nothing there yet
            Path(folder, "universe.csv").write_text("code,name,market,industry,sector,mcap_eok,shares\n009540,HD한국조선해양,KOSPI,조선,조선,1,10\n028300,HLB,KOSDAQ,건강관리장비와용품,바이오,1,2\n", encoding="utf-8")
            Path(folder, "closes.csv").write_text(",009540,028300\n2026-12-29,100.00,\n2026-12-30,110.00,50.00\n2027-01-04,120.00,60.00\n", encoding="utf-8")
            found = st.korean_official(DAY)
            self.assertEqual([(s.symbol, s.name, s.industry, s.worth, s.closes) for s in found], [
                ("009540.KS", "HD한국조선해양", "조선", 1100.0, [("2026-12-29", 100.0), (DAY, 110.0)]), ("028300.KQ", "HLB", "바이오", 100.0, [(DAY, 50.0)]),
            ])
            self.assertEqual(st.korean_official("2027-01-11"), [])  # the other program has stopped
        with patch.dict(os.environ, {"KOREA_CLOSES_DIR": ""}):
            self.assertEqual(st.korean_official(DAY), [])

    def test_a_market_is_read_once_in_a_run(self):
        with patch.object(st, "largest", return_value=[st.Stock("7974.T", "닌텐도(게임)", "게임", 1.0)]) as asked, patch.object(st, "add_closes", side_effect=lambda stocks, day: stocks):
            first, again = st.market("일본", DAY, display=lambda name: name + "!"), st.market("일본", DAY)
        self.assertEqual((asked.call_count, again[0] is first[0], first[0][0].name, first[1]), (1, True, "닌텐도!", 1))  # brackets go: names stand in brackets here

    def test_the_list_of_taiwan_is_kept_for_the_other_runs(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(st, "TAIWAN_KEPT", Path(folder) / "tw.json"), patch.object(st, "add_closes", side_effect=lambda stocks, day: stocks):
            self.assertEqual(st.taiwanese_kept(), [])
            st.market("대만", DAY, lambda: [st.Stock("2330.TW", "台積電", "반도체", 5.0, shares=7.0)], lambda name: "TSMC")
            self.assertEqual([(s.symbol, s.name, s.industry, s.shares) for s in st.taiwanese_kept()], [("2330.TW", "TSMC", "반도체", 7.0)])


class IndustryTest(TestCase):
    def test_a_missing_close_keeps_the_last_one(self):
        """LG에너지솔루션 had no close on 12/29: left out that day, its industry rose 9.9%."""
        big, small = year(100.0, 110.0), year(110.0, 110.0)
        del big[-2]
        index = dict(st.together([stock("큰", "", big, 9e12), stock("작은", "", small, 1e12)]))
        before, missing, last = (index[d] for d in days(3))
        self.assertAlmostEqual(missing / before, 1 + 0.1 * (1e12 / 1.1) / (9e12 / 1.1 + 1e12 / 1.1), places=6)
        self.assertAlmostEqual(last / before, 1.1, places=6)

    def test_a_step_no_stock_can_take_is_not_counted(self):
        self.assertAlmostEqual(st.together([stock("가", "", year(50.0, 50.0))])[-1][1], 100.0)

    def test_korean_industries_are_put_together_from_their_stocks(self):
        stocks = [stock(name, "조선", year(101.0)) for name in "가나다"] + [stock("새내기", "조선", year(900.0, count=30)), stock("라", "작은 업종", year())]
        self.assertEqual([(i.name, round(i.month, 6), i.high) for i in st.korean_industries(stocks, DAY)], [("조선", 1.0, True)])

    def test_the_day_is_the_exchanges_and_no_session_is_missing(self):
        past = [("2026-12-28", 100.0), ("2026-12-29", 110.0)]
        self.assertEqual(st.through([*past, (DAY, 999.0)], DAY, 10.0, "2026-12-29")[-1], (DAY, 110.0 * 1.1))
        self.assertEqual(st.through(past, DAY, 10.0, "2026-12-29")[-1], (DAY, 110.0 * 1.1))  # a chart that is late
        self.assertEqual(st.through(past[:1], DAY, 10.0, "2026-12-29"), [])  # it misses 12/29
        self.assertEqual(st.through([*past, (DAY, 120.0)], DAY, None, "2026-12-29")[-1], (DAY, 120.0))
        self.assertEqual(st.through(past, DAY, None, "2026-12-29"), [])

    def test_the_last_histories_stand_in_for_a_source_that_is_down(self):
        codes = {"은행": 1, "해운": 2}
        with tempfile.TemporaryDirectory() as folder, patch.dict(st.HISTORY_KEPT, {"일본": Path(folder) / "jp.json"}):
            with patch.dict(st.HISTORIES, {"일본": (lambda code: year(100.0 + code), codes, 2)}):
                first = st.asian_industries("일본", DAY, {"은행": 1.0, "해운": 2.0}, "2026-12-29")
            self.assertEqual([(i.name, i.high) for i in first], [("은행", True), ("해운", True)])

            def down(code):
                raise requests.ConnectionError

            with patch.dict(st.HISTORIES, {"일본": (down, codes, 2)}):
                after = st.asian_industries("일본", "2026-12-31", {"은행": 1.0, "해운": -1.0}, DAY)
                self.assertEqual([(i.name, i.high) for i in after], [("은행", True), ("해운", False)])
                self.assertEqual(st.asian_industries("일본", "2027-01-05", {"은행": 1.0, "해운": -1.0}, "2027-01-04"), [])  # too old by then

    def test_american_industries_are_the_funds_with_stocks(self):
        fund = lambda code, *last: etf_flow.Fund(code, 0.0, closes=year(*last), adjusted=year(*[x + 1 for x in last]))
        found = st.american_industries([fund("SMH.O", 105.0), fund("USO", 130.0), fund("SPY", 120.0), fund("XLE", 99.0)], DAY)
        self.assertEqual([(i.name, i.kind, round(i.month, 1), i.high) for i in found], [("반도체", "기술", 6.0, True), ("에너지", "에너지", 0.0, False)])

    def test_codes_name_every_index_of_the_day(self):
        from global_market_analyzer import TAIWAN_SECTORS
        from modules.asia_sectors import TOPIX

        self.assertEqual(set(st.TOPIX_CODES), set(TOPIX.values()))
        self.assertEqual(set(TAIWAN_SECTORS.values()) - set(st.TAIWAN_CODES), {"친환경", "디지털·클라우드", "생활용품"})
        self.assertLessEqual(set(st.TAIWAN_CODES), set(TAIWAN_SECTORS.values()))


class SharedTest(TestCase):
    up, flat, down = year(101.0), year(), year(99.0)

    def markets(self, **stocks):
        """한국=[(name, industry, closes, worth)]"""
        return {country: [st.Stock(name, name, industry, worth, closes=closes) for name, industry, closes, worth in rows] for country, rows in stocks.items()}

    def found(self, at=st.at_high, **stocks):
        return [(name, [(country, [s.name for s in hit]) for country, hit, _ in where]) for name, where in st.shared(self.markets(**stocks), at)]

    def test_the_same_business_under_its_names_in_each_market(self):
        got = self.found(
            한국=[("지니언스", "소프트웨어", self.up, 1.0), ("안랩", "소프트웨어", self.flat, 5.0)], 일본=[("NEC", "IT서비스", self.up, 5.0), ("NRI", "IT서비스", self.up, 9.0)],
            대만=[("SYSTEX", "정보서비스", self.up, 1.0)], 미국=[("은행A", "은행", self.up, 1.0), ("비자", "상업서비스", self.up, 1.0)],
        )
        self.assertEqual(got, [("소프트웨어·IT서비스", [("한국", ["지니언스"]), ("일본", ["NRI", "NEC"]), ("대만", ["SYSTEX"])])])

    def test_a_tenth_of_its_value_or_three_of_its_stocks(self):
        japan = [("일본은행", "은행", self.up, 1.0)]
        small = lambda count: [(f"신고가{i}", "은행", self.up, 0.01) for i in range(count)] + [(f"대형{i}", "은행", self.flat, 100.0) for i in range(20)]
        self.assertEqual(self.found(일본=japan, 한국=small(2)), [])
        self.assertEqual(len(self.found(일본=japan, 한국=small(3))), 1)  # 3 of 23
        self.assertEqual(len(self.found(일본=japan, 한국=[("신고가", "은행", self.up, 12.0), ("대형", "은행", self.flat, 100.0)])), 1)

    def test_one_company_in_two_places_is_not_two_markets(self):
        cosco = [("코스코해운", "해운", self.up, 1.0)]
        self.assertEqual(self.found(중국=cosco, 홍콩=[("COSCO해운", "해운", self.up, 1.0)]), [])  # one region
        self.assertEqual(self.found(대만=[("TSMC", "반도체", self.up, 1.0)], 미국=[("TSMC ADR", "반도체", self.up, 1.0)]), [])
        self.assertEqual(self.found(미국=[("매뉴라이프 파이낸셜", "보험", self.up, 1.0)], 홍콩=[("매뉴라이프 파이낸셜 (홍리생명금융)", "보험", self.up, 1.0)]), [])
        self.assertEqual(self.found(일본=[("NYK 라인", "해운", self.up, 1.0)], 중국=cosco, 홍콩=[("COSCO해운", "해운", self.up, 1.0)])[0][1], [("일본", ["NYK 라인"]), ("중국", ["코스코해운"]), ("홍콩", ["COSCO해운"])])

    def test_lows_and_every_market_as_of_its_own_last_session(self):
        new_york = [(f"{date.fromisoformat(day) - timedelta(days=1)}", close) for day, close in self.down]
        self.assertEqual(self.found(st.at_low, 한국=[("기업은행", "은행", self.down, 1.0)], 미국=[("뱅크오브아메리카", "은행", new_york, 1.0)]), [("은행", [("한국", ["기업은행"]), ("미국", ["뱅크오브아메리카"])])])

    def test_the_lines(self):
        every = {country: [(f"{country}은행{i}", "은행", self.up, 9.0 - i) for i in range(n)] + [(f"{country}해운", "해운", self.up if country != "미국" else self.flat, 1.0)] for country, n in (("한국", 1), ("일본", 3), ("미국", 2))}
        self.assertEqual(st.shared_lines(self.markets(**every)), [
            "여러 시장 공통 업종 (52주, 종가 기준, 대만·중국·홍콩 제외)",
            "• 신고가 은행: 한국(한국은행0), 일본(일본은행0 외 2), 미국(미국은행0 외 1)", "• 신고가 해운: 한국(한국해운), 일본(일본해운)", "• 신저가: 없음",
        ])

    def test_a_strong_day_names_three_and_lists_the_rest(self):
        names = ["은행", "보험", "해운", "항공", "통신", "조선", "철강", "기계", "인터넷", "통신장비"]
        everywhere = {country: [(f"{country}{name}", name, self.up, 1.0) for name in names] for country in st.COUNTRIES}
        block = st.shared_lines(self.markets(**everywhere))
        self.assertEqual((block[0], len(block)), ("여러 시장 공통 업종 (52주, 종가 기준)", 6))
        self.assertEqual(block[4], "• 신고가 그 밖: 항공, 통신, 조선, 철강, 기계 외 2개")

    def compared(self, day=DAY, **last):
        """last: country=the day its closes end, or None when it cannot be read"""
        def market(country, *_, **__):
            end = last.get(country, day)
            if end is None:
                raise requests.ConnectionError
            closes = list(zip(days(250, end), [100.0] * 249 + [101.0]))
            return [st.Stock(country, country, "은행", 1.0, closes=closes)], 1

        with patch.object(st, "market", side_effect=market):
            return st.compare(day)()

    def test_a_market_that_cannot_be_compared_is_named(self):
        self.assertEqual(self.compared()[1], "• 신고가 은행: 한국(한국), 일본(일본), 대만(대만), 미국(미국), 중국(중국), 홍콩(홍콩)")
        self.assertEqual(self.compared(미국="2026-12-29")[0], "여러 시장 공통 업종 (52주, 종가 기준)")  # New York has not opened yet
        self.assertEqual(self.compared(미국=None, 중국="2026-12-24")[0], "여러 시장 공통 업종 (52주, 종가 기준, 미국·중국 제외)")
        self.assertEqual(self.compared(일본=None, 대만=None, 중국=None, 홍콩=None), [])  # two are not "several"

    def test_every_industry_of_every_market_has_a_place(self):
        from modules.industries import ABROAD, BY_STOCK, KOREAN, SHARED

        names = {*KOREAN.values(), *ABROAD.values(), *BY_STOCK.values(), *material.TAIWAN_INDUSTRY.values()}
        self.assertEqual(names - set(SHARED), {"교육", "농업기술", "상업서비스", "환경"})


class LinesTest(TestCase):
    def test_the_block(self):
        industries = [st.Industry("해운", 10.7, True), st.Industry("항공", 8.1, True), st.Industry("은행", -5.6, False), st.Industry("보험", 0.04, False)]
        stocks = [stock("NYK 라인", "해운", year(101.0), 3e12), stock("미쓰이상선", "해운", year(101.0), 2e12), stock("가와사키", "해운", year(101.0), 1e12),
                  stock("NTT", "통신", year(101.0), 9e12), stock("토요타", "자동차", year(99.0), 5e13)]
        self.assertEqual(st.lines(industries, stocks, DAY), [
            "업종 흐름 (52주 신고가는 종가 기준)",
            "• 52주 신고가 업종: 해운, 항공",
            "• 52주 신고가 종목(시총 상위 5개 중 4개): 해운(NYK 라인, 미쓰이상선 외 1), 통신(NTT)",
            "• 최근 1개월 강세: 해운(+10.7%), 항공(+8.1%)",
            "• 최근 1개월 약세: 은행(-5.6%)",
        ])

    def test_nothing_at_a_high_is_said_and_a_missing_part_is_not(self):
        flat = [stock("가", "은행", year())]
        self.assertEqual(st.lines([st.Industry("은행", -1.0, False)], flat, DAY)[1:3], ["• 52주 신고가 업종: 없음", "• 52주 신고가 종목: 시총 상위 1개 중 없음"])
        self.assertEqual(st.lines([], flat, DAY), [st.HEADING, "• 52주 신고가 종목: 시총 상위 1개 중 없음"])
        self.assertEqual(st.lines([], [], DAY), [])

    def test_a_strong_market_stays_short(self):
        industries = [st.Industry(f"업종{i}", 20.0 - i, True) for i in range(9)]
        stocks = [stock(f"종목{i}", f"업종{i}", year(101.0), 1e13 - i) for i in range(12)]
        block = st.lines(industries, stocks, DAY)
        self.assertTrue(block[1].endswith("업종5 외 3개"))
        self.assertTrue(block[2].endswith("업종9(종목9) 외 2개 업종"))  # ten stocks are named
        self.assertTrue(st.lines(industries, stocks[:9], DAY)[2].endswith("업종8(종목8)"))
        self.assertEqual(block[3].count("%"), 4)
        self.assertEqual(block[4], "• 최근 1개월 약세: 없음")

    def test_two_funds_of_a_kind_at_most(self):
        industries = [st.Industry(n, m, False, k) for n, m, k in (("사이버보안", 21.4, "기술"), ("클라우드", 9.6, "기술"), ("인터넷", 7.2, "기술"), ("방산", 3.3, "산업"))]
        self.assertEqual([i.name for i in st._ranked(industries, True)], ["사이버보안", "클라우드", "방산"])

    def test_a_failure_costs_the_block_only(self):
        with patch.object(st, "_build", side_effect=RuntimeError("x")):
            self.assertEqual(st.start("한국", DAY)(), [])

    def test_too_few_stocks_read_is_no_ranking(self):
        some = [stock(str(i), "은행", year()) for i in range(10)]
        with patch.object(st, "korean", return_value=some), patch.object(st, "add_closes", return_value=some[:8]), patch.dict(os.environ, {"KOREA_CLOSES_DIR": ""}):
            self.assertEqual(st.start("한국", DAY)(), [])


class PlaceTest(TestCase):
    def section(self, sectors=True):
        section = new_section("일본", DAY)
        quote(section, "니케이 225", "0.5", "지수")
        section["before"] = ["주요 지수:", "• 니케이 225 +0.50%"] + (sector_lines({"해운": 4.3, "은행": -0.2}) if sectors else []) + ["", "거래대금 TOP10: 키옥시아(+4.09%)"]
        return section

    def text(self, section):
        review = {"title": "t", "date": DAY, "sections": [section]}
        kept = [{"summary": [], "flow": [], "macro": [], "reasons": [], "sectors": [], "figures": []}]
        return structured.render(kept, review), structured.prompt(review)

    def test_it_stands_under_the_days_sectors_and_the_model_never_sees_it(self):
        plain_text, plain_prompt = self.text(self.section())
        section = self.section()
        section["trend"] = ["업종 흐름", "• 최근 1개월 강세: 해운(+12.5%)"]
        text, prompt = self.text(section)
        self.assertIn("• 하락: 은행(-0.20%)\n\n업종 흐름\n• 최근 1개월 강세: 해운(+12.5%)\n\n거래대금 TOP10", text)
        self.assertEqual(prompt, plain_prompt)
        self.assertEqual(text.replace("\n업종 흐름\n• 최근 1개월 강세: 해운(+12.5%)\n", ""), plain_text)

    def test_every_review_waits_for_its_block_and_the_shared_one_stands_once(self):
        begin = Mock(side_effect=lambda country, *_, **__: lambda: [country])
        make = lambda country: (lambda *_, **__: {"country": country})

        def asia(country, data, doc, day, stories, trends):
            trends[country] = begin(country)
            return {"country": country}

        with patch.object(material.sector_trend, "start", begin), patch.object(material.sector_trend, "compare", Mock(side_effect=lambda *_: lambda: ["공통"])) as shared, \
                patch.object(material.us, "collect", return_value={"etf_funds": ["펀드"]}), patch.object(material.korea, "collect", return_value={}), \
                patch.object(material.other, "collect", return_value={}), patch.object(material.asia_reasons, "fetch", return_value=[]), patch("naver_scraper.fetch_global_indicators"), \
                patch.object(material, "us_section", make("미국")), patch.object(material, "korea_section", make("한국")), patch.object(material, "asia_section", asia):
            shown = lambda region, closed=frozenset(): [s["trend"] for review in material.prepare(region, DAY, None, closed) for s in review["sections"]]
            self.assertEqual(shown("us"), [["미국", "", "공통"]])
            self.assertEqual(begin.call_args_list[0][1]["funds"], ["펀드"])
            self.assertEqual(shown("korea"), [["한국", "", "공통"]])
            self.assertEqual(shown("other"), [["중국"], ["홍콩"], ["일본"], ["대만"]])
            self.assertEqual(shared.call_count, 2)
            self.assertEqual(shown("other", {"한국", "중국"}), [["홍콩", "", "공통"], ["일본"], ["대만"]])  # no Korean review that day

    def test_without_the_days_sectors_it_follows_the_indices(self):
        section = self.section(sectors=False)
        section["trend"] = ["업종 흐름", "• x"]
        self.assertIn("• 니케이 225 +0.50%\n\n업종 흐름\n• x\n\n거래대금", self.text(section)[0])

    def test_a_day_saved_before_this_can_be_replayed(self):
        section = self.section()
        del section["trend"]
        self.assertNotIn("업종 흐름", self.text(json.loads(json.dumps(section)))[0])


if __name__ == "__main__":
    unittest.main()
