import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from gemini_reporter import build_prompt
from modules import etf_flow as ef
from modules import report_guard

EST = timezone(timedelta(hours=-5))
DAY = "2026-12-24"


def chart(days=25, close=100.0, volume=1000, last=None, regular=None, adjusted=None, price=None):
    """Yahoo's answer for a fund that did not move until its last day."""
    opened = datetime(2026, 12, 24, 9, 30, tzinfo=EST)
    stamps = [int((opened - timedelta(days=days - 1 - i)).timestamp()) for i in range(days)]
    closes, volumes = [close] * days, [volume] * days
    if last:
        closes[-1], volumes[-1] = last
    return {
        "meta": {
            "gmtoffset": -18000, "regularMarketTime": stamps[-1], "regularMarketPrice": (price or (0, 0))[0],
            "regularMarketVolume": (price or (0, 0))[1],
            "currentTradingPeriod": {"regular": regular or {"start": stamps[-1], "end": stamps[-1] + 23400}},
        },
        "timestamp": stamps,
        "indicators": {
            "quote": [{"close": closes, "volume": volumes}],
            "adjclose": [{"adjclose": adjusted or list(closes)}],
        },
    }


def fund(code, change=0.0, times=1.0, average=1e9):
    return ef.Fund(code, change, times * average, average)


def market(**changed):
    """Every fund flat and trading as usual, except the ones given as SYMBOL=(change, times)."""
    funds = []
    for code in ef.FUNDS:
        change, times, *rest = changed.get(code.split(".")[0], (0.1, 1.0))
        funds.append(fund(code, change, times, *rest))
    return funds


def line(table, label):
    return next(row for row in table.splitlines() if row.startswith(f"• {label}:"))


class ChartTest(unittest.TestCase):
    def test_a_payout_is_not_a_loss(self):
        # Korea fund, 2026-12-15: price -14.45%, of which 11.5% was paid out.
        got = ef.read_chart(chart(last=(85.55, 1000), adjusted=[88.47] * 24 + [85.55]), DAY)
        self.assertAlmostEqual(got["change"], -3.30, places=2)

    def test_a_year_of_closes_is_kept_with_and_without_payouts(self):
        got = ef.read_chart(chart(last=(85.55, 1000), adjusted=[88.47] * 24 + [85.55]), DAY)
        self.assertEqual((got["closes"][-2:], got["adjusted"][-2:]), ([("2026-12-23", 100.0), (DAY, 85.55)], [("2026-12-23", 88.47), (DAY, 85.55)]))
        self.assertEqual(ef.read_chart(chart(), "2026-12-23")["closes"][-1][0], "2026-12-23")

    def test_value_is_compared_with_the_twenty_days_before(self):
        got = ef.read_chart(chart(last=(110.0, 3000)), DAY)
        self.assertEqual((got["value"], got["average"], got["previous"]), (330000.0, 100000.0, "2026-12-23"))
        self.assertIsNone(ef.read_chart(chart(days=15), DAY)["average"])

    def test_an_empty_newest_bar_is_filled_from_the_quote(self):
        got = ef.read_chart(chart(last=(None, None), price=(102.0, 5000)), DAY)
        self.assertAlmostEqual(got["change"], 2.0)
        self.assertEqual(got["value"], 510000.0)

    def test_another_session_is_not_used(self):
        got = ef.read_chart(chart(), "2026-12-25")
        self.assertIsNone(got["change"])
        self.assertIsNone(got["value"])

    def test_an_early_close_is_noticed(self):
        start = int(datetime(2026, 12, 24, 9, 30, tzinfo=EST).timestamp())
        self.assertTrue(ef.read_chart(chart(regular={"start": start, "end": start + 12600}), DAY)["short"])
        self.assertFalse(ef.read_chart(chart(), DAY)["short"])


class ChangeTest(unittest.TestCase):
    def test_the_source_that_missed_a_payout_loses(self):
        self.assertEqual(ef.agreed_change(0.83, 0.43), 0.83)  # airlines fund, 2026-12-24: Yahoo was late
        self.assertEqual(ef.agreed_change(-0.22, 2.03), 2.03)
        self.assertEqual(ef.agreed_change(0.50, 0.52), 0.50)
        self.assertEqual((ef.agreed_change(None, 1.0), ef.agreed_change(1.0, None)), (1.0, 1.0))
        self.assertIsNone(ef.agreed_change(None, None))

    def test_an_unexplained_gap_leaves_the_fund_out(self):
        self.assertIsNone(ef.agreed_change(300.0, 0.5))

    def test_a_chart_that_skipped_a_session_does_not_set_the_change(self):
        good = {"change": 1.0, "value": 2e9, "average": 1e9, "previous": "2026-12-23", "short": False}
        gap = {**good, "change": 9.0, "previous": "2026-12-22"}
        with patch.object(ef, "_quotes", return_value={"SPY": (1.0, 2e9)}), patch.object(
            ef, "_chart", side_effect=lambda code, _: gap if code in {"SPY", "DIA"} else good
        ):
            funds, short = ef.collect(DAY)
        found = {f.code: f.change for f in funds}
        self.assertEqual(found["SPY"], 1.0)
        self.assertNotIn("DIA", found)
        self.assertEqual((len(funds), short), (len(ef.FUNDS) - 1, False))


class TableTest(unittest.TestCase):
    def test_gains_and_losses_with_turnover_beside_them(self):
        table = ef.table(market(IBIT=(5.36, 0.8), SMH=(-4.74, 0.9), UNG=(-2.13, 1.5)))
        self.assertTrue(line(table, "수익률 상위").startswith("• 수익률 상위: 비트코인 IBIT(+5.36%, 0.8배), "))
        self.assertTrue(line(table, "수익률 하위").startswith("• 수익률 하위: 반도체 SMH(-4.74%, 0.9배), 천연가스 UNG(-2.13%, 1.5배), "))
        self.assertIn(f"• 전체: 상승 {len(ef.FUNDS) - 2} · 하락 2, 거래대금 1.0배", table)
        for label in ef.LISTS:
            self.assertEqual(line(table, label).count("배"), ef.TOP)

    def test_two_of_a_kind_at_most(self):
        table = ef.table(market(USO=(9, 1), XOP=(8, 1), OIH=(7, 1), XLE=(6, 1), GLD=(2, 1)))
        self.assertTrue(line(table, "수익률 상위").startswith("• 수익률 상위: 원유 USO(+9.00%, 1.0배), 석유개발 XOP(+8.00%, 1.0배), 금 GLD(+2.00%"))
        self.assertNotIn("유전서비스", line(table, "수익률 상위"))

    def test_turnover_stands_beside_a_return_and_ranks_nothing(self):
        """The two lists by turnover are gone (decided 2026-12-29)."""
        table = ef.table(market(FDN=(-3.0, 14.7, 1e8), XLB=(-3.9, 1.7)))
        self.assertEqual([row.split(":")[0] for row in table.splitlines()[1:]], ["• 전체", "• 수익률 상위", "• 수익률 하위"])
        self.assertIn("인터넷 FDN(-3.00%, 14.7배)", line(table, "수익률 하위"))

    def test_an_early_close_is_said(self):
        self.assertIn("(조기 폐장)", ef.table(market(), True).splitlines()[1])
        self.assertNotIn("조기 폐장", ef.table(market()))

    def test_without_volumes_only_the_returns_are_shown(self):
        table = ef.table([ef.Fund(code, 0.1) for code in ef.FUNDS])
        self.assertNotIn("배)", line(table, "수익률 상위"))
        self.assertNotIn("None", table)

    def test_volumes_for_part_of_the_list_do_not_speak_for_all(self):
        funds = market(IBIT=(5.36, 3.0))
        for one in funds[: len(funds) // 2]:
            one.average = None
        self.assertNotIn("거래대금", ef.table(funds).splitlines()[1])

    def test_too_little_data_means_no_table(self):
        self.assertEqual(ef.table(market()[: ef.MIN_FUNDS - 1]), "")
        with patch.object(ef, "collect", side_effect=RuntimeError):
            self.assertEqual(ef.build(DAY), "")

    def test_zero_has_no_sign(self):
        self.assertEqual([ef._percent(x) for x in (0.0, -0.001, 0.79, -0.67)], ["0.00%", "0.00%", "+0.79%", "-0.67%"])

    def test_names_are_distinct_and_unrecorded_payers_are_out(self):
        self.assertEqual(len({name for name, _ in ef.FUNDS.values()}), len(ef.FUNDS))
        self.assertFalse({"UUP", "DBA"} & {code.split(".")[0] for code in ef.FUNDS})


class InsertTest(unittest.TestCase):
    TABLE = ef.table(market(IBIT=(5.36, 0.8)))
    CONTEXT = f"[미국]\n\n<top_value_stocks:US>\n- x\n\n{ef.TAG}\n{TABLE}\n\n<news:US_market>\n- title"
    REPORT = "26.12.24 미국 마감시황\n\nNYSE 거래대금 TOP10: 비자(+1.51%)\n\nDaily Review\n• ETF로 보면 비트코인 ETF(+5.36%) 상승"

    def test_goes_above_the_daily_review_unchanged(self):
        self.assertEqual(
            ef.insert(self.REPORT, self.CONTEXT),
            self.REPORT.replace("Daily Review", self.TABLE + "\n\nDaily Review"),
        )

    def test_a_list_the_model_retyped_is_replaced(self):
        typed = self.REPORT.replace("Daily Review", "ETF 흐름 (배수는 …)\n• 수익률 상위: 비트코인 IBIT(+6.00%)\n• 거래대금 증감 상위: 지방채 MUB(2.3배, +0.22%)\n\nDaily Review")
        text = ef.insert(typed, self.CONTEXT)
        self.assertNotIn("+6.00%", text)
        self.assertNotIn("거래대금 증감", text)
        self.assertEqual(text.count("수익률 상위"), 1)
        self.assertIn("• ETF로 보면 비트코인 ETF(+5.36%) 상승", text)

    def test_the_us_part_of_a_combined_report(self):
        text = ef.insert("[한국]\nDaily Review\n• 가\n[미국]\nDaily Review\n• 나", self.CONTEXT)
        self.assertLess(text.index("• 가"), text.index("ETF 흐름"))
        self.assertLess(text.index("ETF 흐름"), text.index("• 나"))

    def test_without_a_review_heading_it_goes_last_and_without_a_table_nothing_changes(self):
        self.assertTrue(ef.insert("26.12.24 미국 마감시황\n• 가", self.CONTEXT).endswith(self.TABLE))
        self.assertEqual(ef.insert(self.REPORT, "[미국]\n<news:US>\n- x"), self.REPORT)
        tagged = ef.insert(self.REPORT.replace("Daily Review", "<Daily Review>"), self.CONTEXT)
        self.assertLess(tagged.index("ETF 흐름"), tagged.index("<Daily Review>"))

    def test_the_final_check_leaves_etf_names_alone(self):
        text = "• ETF로 보면 방산 ETF(+1.94%), 로봇 ETF(+1.80%), 사이버보안 ETF(+1.41%) 상승"
        table = ef.table(market(ITA=(1.94, 1), BOTZ=(1.80, 1), CIBR=(1.41, 1)))
        self.assertEqual(report_guard.check(text, f"[미국]\n{ef.TAG}\n{table}"), text)

    def test_only_the_us_review_is_told_about_the_table(self):
        self.assertIn("ETF로 보면", build_prompt("[미국]", "us"))
        self.assertNotIn("<etf_flow", build_prompt("[한국]", "korea"))


if __name__ == "__main__":
    unittest.main()
