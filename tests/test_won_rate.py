import unittest
from datetime import datetime
from unittest.mock import patch

import pandas as pd

from modules import won_rate as wr


def at(text):
    return datetime.fromisoformat(text + "+09:00")


NEWS = [
    (at("2026-12-22T15:37:00"), "[외환] 달러-원 환율 6.9원 오른 1,339.3원(15:30 기준가) - SBS Biz"),
    (at("2026-12-23T15:39:00"), "[외환] 원/달러 환율 0.4원 내린 1,338.9원(15:30 기준가) - 연합뉴스"),
    (at("2026-12-23T15:41:00"), "[외환] 달러-원 환율 0.4원 내린 1,338.90원(15:30 기준가) - SBS Biz"),
    (at("2026-12-23T09:01:00"), "[외환] 원/달러 환율 2.2원 내린 1,337.1원(개장)"),
]


def table(rate="1,339.50"):
    return pd.DataFrame([
        {"종목명": "코스피", "현재가": "5,223.44", "전일대비": "▲ 50.03", "등락률(%)": "0.97"},
        {"종목명": "미국 USD", "현재가": rate, "전일대비": "▲ 1.00", "등락률(%)": "0.07"},
    ])


class WonRateTest(unittest.TestCase):
    def use(self, close, rate="1,339.50"):
        with patch.object(wr, "seoul_close", return_value=close):
            return wr.use_seoul_close(table(rate), "2026-12-23")

    def test_reads_the_close_of_that_day(self):
        self.assertEqual(wr.parse(NEWS, "2026-12-23"), (1338.9, -0.4))
        self.assertEqual(wr.parse(NEWS, "2026-12-22"), (1339.3, 6.9))
        self.assertIsNone(wr.parse(NEWS, "2026-12-24"))

    def test_yesterdays_story_stamped_today_or_a_conflict_is_not_used(self):
        old = (at("2026-12-23T15:50:00"), NEWS[0][1])
        self.assertEqual(wr.parse([*NEWS, old], "2026-12-23"), (1338.9, -0.4))
        self.assertIsNone(wr.parse([NEWS[0], old], "2026-12-23"))
        other = (at("2026-12-23T15:50:00"), "[외환] 원/달러 환율 0.9원 오른 1,340.2원(15:30 기준가)")
        self.assertIsNone(wr.parse([*NEWS, other], "2026-12-23"))

    def test_direction_follows_the_close_not_the_posted_rate(self):
        row = self.use((1338.9, -0.4)).iloc[1]
        self.assertEqual((row["현재가"], row["전일대비"], row["등락률(%)"]), ("1,338.90", "▼ 0.40", "-0.03"))
        self.assertEqual(self.use((1338.9, -0.4)).iloc[0]["현재가"], "5,223.44")

    def test_without_a_confirmed_close_no_direction_is_given(self):
        for close, rate in ((None, "1,339.50"), ((1138.9, -0.4), "1,339.50")):
            row = self.use(close, rate).iloc[1]
            self.assertEqual((row["종목명"], row["현재가"], row["등락률(%)"]), (wr.UNKNOWN, "1,339.50", "-"))

    def test_a_failed_search_or_a_table_without_the_dollar_is_harmless(self):
        with patch.object(wr.requests, "get", side_effect=wr.requests.ConnectionError):
            self.assertIsNone(wr.seoul_close("2026-12-23"))
        self.assertTrue(wr.use_seoul_close(pd.DataFrame(), "2026-12-23").empty)


if __name__ == "__main__":
    unittest.main()
