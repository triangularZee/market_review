import contextlib
import io
import unittest
from unittest.mock import patch

import requests

import main
import telegram_sender
from gemini_reporter import _clean_response
from modules import trading_day

ALL = ["한국", "중국", "홍콩", "일본", "대만"]


def run(region, closed, extra=()):
    """(제목에 들어간 나라, 휴장 표시) 를 보낸 순서대로."""
    sent = []

    def report(context, region, report_date=None, countries=None):
        return "본문 " + "·".join(countries or [region])

    with (
        patch("sys.argv", ["main.py", "--region", region, "--no-digest", *extra]),
        patch.object(main, "closed_countries", side_effect=lambda wanted: set(closed) & set(wanted)),
        patch.object(main.other, "collect", return_value={"markets": {}, "news": {}}),
        patch.object(main, "fetch_global_indicators", return_value=None),
        patch.object(main, "collect_context", return_value="x"),
        patch.object(main, "generate_report", side_effect=report),
        contextlib.redirect_stdout(io.StringIO()) as out,
    ):
        main.main()
        sent = [line for line in out.getvalue().splitlines() if line.startswith("본문") or line.endswith("] 휴장")]
    return sent


class TradingDayTest(unittest.TestCase):
    def test_christmas_leaves_out_closed_markets(self):
        self.assertEqual(run("other", ["한국", "홍콩", "대만"]), ["본문 중국", "[홍콩] 휴장", "본문 일본", "[대만] 휴장"])
        self.assertEqual(run("korea", ["한국"]), [])

    def test_a_message_with_every_market_closed_is_not_sent(self):
        self.assertEqual(run("other", ["중국", "홍콩"]), ["본문 일본·대만"])
        self.assertEqual(run("other", ALL), [])
        self.assertEqual(run("us", ["미국"]), [])

    def test_normal_day_and_past_dates_are_unchanged(self):
        self.assertEqual(run("other", []), ["본문 중국·홍콩", "본문 일본·대만"])
        self.assertEqual(run("korea", ["한국"], ["--report-date", "2026-12-21"]), ["본문 korea"])

    def test_closed_only_when_the_last_trade_is_older_than_today(self):
        dates = {"한국": "2026-12-24", "중국": "2026-12-25", "일본": ""}
        with (
            patch.object(trading_day, "last_traded", side_effect=dates.get),
            patch.object(trading_day, "_today", return_value="2026-12-25"),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(trading_day.closed_countries(list(dates)), {"한국"})

    def test_single_country_title_survives_cleaning(self):
        self.assertTrue(_clean_response("메모\n26.12.25 중국 마감시황\n• 상승").startswith("26.12.25 중국 마감시황"))

    def test_send_error_never_shows_the_token(self):
        error = requests.ConnectionError("https://api.telegram.org/bot123:SECRET/sendMessage")
        with (
            patch.dict("os.environ", {"TELEGRAM_BOT_TOKEN": "123:SECRET", "TELEGRAM_CHAT_ID": "1"}),
            patch.object(telegram_sender.requests, "post", side_effect=error),
        ):
            with self.assertRaises(RuntimeError) as caught:
                telegram_sender.send_telegram("x", retries=0)
        self.assertNotIn("SECRET", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
