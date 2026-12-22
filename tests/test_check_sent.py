import contextlib
import io
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import check_sent
import main

NOW = datetime(2026, 12, 25, 18, 35, tzinfo=check_sent.KST)


class CheckSentTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name) / "logs"
        for target, value in (("FOLDER", self.folder), ("_now", lambda: NOW)):
            patcher = patch.object(check_sent, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def alert(self, which="asia"):
        with (
            patch("sys.argv", ["check_sent.py", which]),
            patch("telegram_sender.send_telegram") as send,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            check_sent.main()
        return send.call_args[0][0] if send.called else ""

    def run_review(self, region, closed=(), fail=()):
        def send(text):
            if any(name in text for name in fail):
                raise RuntimeError("Telegram 전송 실패: ConnectionError")

        with (
            patch("sys.argv", ["main.py", "--region", region, "--no-digest", "--send-telegram"]),
            patch.object(main, "closed_countries", side_effect=lambda wanted: set(closed) & set(wanted)),
            patch.object(main.other, "collect", return_value={"markets": {}, "news": {}}),
            patch.object(main, "fetch_global_indicators", return_value=None),
            patch.object(main, "collect_context", return_value="x"),
            patch.object(main, "generate_report", side_effect=lambda c, r, d=None, countries=None: "·".join(countries or [r])),
            patch("telegram_sender.send_telegram", side_effect=send),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.suppress(SystemExit, RuntimeError),
        ):
            main.main()

    def test_silent_when_everything_went_out(self):
        self.run_review("korea")
        self.run_review("other")
        self.assertEqual(self.alert(), "")

    def test_names_only_the_message_that_failed(self):
        self.run_review("korea")
        self.run_review("other", fail=["일본"])
        self.assertIn("안 나간 시황: 일본·대만\n", self.alert())

    def test_nothing_ran_at_all(self):
        self.assertIn("한국, 중국·홍콩, 일본·대만", self.alert())
        self.assertIn("미국", self.alert("us"))

    def test_closed_markets_are_not_a_failure(self):
        self.run_review("korea", closed=["한국"])
        self.run_review("other", closed=["한국", "홍콩", "일본", "대만"])  # 중국만 열림
        self.assertEqual(self.alert(), "")
        self.run_review("us", closed=["미국"])
        self.assertEqual(self.alert("us"), "")

    def test_yesterday_does_not_count(self):
        with patch.object(check_sent, "_now", return_value=NOW.replace(day=24)):
            check_sent.record("미국", "발송")
        self.assertIn("미국", self.alert("us"))

    def test_error_line_is_shown_without_a_token(self):
        self.folder.mkdir()
        (self.folder / "market.log").write_text("x\nRuntimeError: bot12345678:AAAAAAAAAAAAAAAAAAAAAAAAA 503\n", encoding="utf-8")
        text = self.alert("us")
        self.assertIn("RuntimeError: bot*** 503", text)

    def test_unwritable_folder_never_stops_a_review(self):
        self.folder.parent.joinpath("logs").write_text("", encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            check_sent.record("한국", "발송")


if __name__ == "__main__":
    unittest.main()
