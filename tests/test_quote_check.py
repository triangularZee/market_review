import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gemini_reporter import build_prompt
from modules import quote_check, telegram_digest

TABLE = """[미국]
- NASDAQ 거래대금 TOP10: 엔비디아(+0.72%), AMD(어드밴스드 마이크로 디바이시스)(-1.34%)
• 수익률 상위: 비트코인 IBIT(+5.36%, 0.8배), 로봇 BOTZ(+1.82%, 0.5배)"""
NOTES = "\n<telegram:미국>\n- [B·마감 후·마감 정리] 과창50지수 -1.83% 마감"


class FakeQuotes:
    """name -> (listed name, change, sure)"""

    def __init__(self, stocks=(), indices=()):
        self.stocks, self.indices = dict(stocks), dict(indices)

    def stock(self, name):
        return self.stocks.get(name)

    def index(self, name):
        return self.indices.get(name)


def quiet(function, *args):
    with contextlib.redirect_stdout(io.StringIO()) as out:
        result = function(*args)
    return result, out.getvalue()


class QuoteCheckTest(unittest.TestCase):
    def check(self, report, stocks=(), indices=()):
        return quiet(quote_check.check, report, TABLE + NOTES, "20261224", FakeQuotes(stocks, indices))

    def test_numbers_from_the_table_are_left_alone(self):
        report = "• 엔비디아(+0.72%) 상승. AMD(어드밴스드 마이크로 디바이시스)(-1.34%) 하락\n• 비트코인 ETF(+5.36%, 0.8배)와 로봇 ETF(+1.82%) 강세"
        self.assertEqual(self.check(report)[0], report)

    def test_a_number_from_the_session_becomes_the_close(self):
        text, log = self.check("• 앤트로픽(-10.00%)은 차익실현으로 하락", {"앤트로픽": ("앤트로픽", -4.24, True)})
        self.assertEqual(text, "• 앤트로픽(-4.24%)은 차익실현으로 하락")
        self.assertIn("시세 -4.24% 로 바꿈", log)

    def test_a_reason_for_a_move_that_did_not_happen_goes(self):
        text, _ = self.check(
            "• 엔비디아(+0.72%) 상승. 희토류 수출 금지 검토에 MP 머터리얼즈(+6.10%) 급등. 거래 한산\n• MP 머터리얼즈(+6.10%) 급등",
            {"MP 머터리얼즈": ("MP 머터리얼즈", -1.84, True)},
        )
        self.assertEqual(text, "• 엔비디아(+0.72%) 상승. 거래 한산")

    def test_without_a_sure_quote_the_number_goes_and_the_name_stays(self):
        text, _ = self.check("• 에너지(-0.36%)와 이름모름(+3.00%, 0.5배) 상승", {"에너지": ("에너지 퓨얼스", 3.05, False)})
        self.assertEqual(text, "• 에너지와 이름모름 상승")

    def test_a_similar_name_counts_when_the_number_agrees(self):
        report = "• 포드(+1.27%) 상승"
        self.assertEqual(self.check(report, {"포드": ("포드 모터", 1.27, False)})[0], report)

    def test_index_is_compared_with_its_chart_or_a_closing_note(self):
        report = "• 필라델피아 반도체지수(-0.90%) 약세, 과창50지수(-1.83%) 하락"
        self.assertEqual(self.check(report, indices={"필라델피아 반도체지수": -0.93})[0], report)
        self.assertEqual(self.check("• 필라델피아 반도체지수(-0.90%) 약세", indices={"필라델피아 반도체지수": -1.5})[0], "• 필라델피아 반도체지수(-1.50%) 약세")

    def test_a_failure_keeps_the_review(self):
        with patch.object(quote_check, "_check", side_effect=KeyError("x")):
            self.assertEqual(self.check("• 그대로")[0], "• 그대로")

    def test_reversed_reason_post_is_left_out(self):
        def post(text, *moves):
            return {"text_internal": text, "moves": [dict(zip(("name", "ticker", "dir"), move)) for move in moves]}

        doc = {"items": [
            post("MP 급등", ("MP Materials", "MP", "up")), post("MP 하락", ("MP Materials", "MP", "down")),
            post("둘 다 급등", ("MP Materials", "MP", "up"), ("엔비디아", "NVDA", "up")), post("모르는 종목", ("?", "", "up")), {"text_internal": "마감 정리", "moves": []},
        ]}
        quotes = FakeQuotes({"MP": ("MP", -1.84, True), "NVDA": ("엔비디아", 4.4, True)})
        result, log = quiet(quote_check.drop_reversed, doc, "20261223", quotes)
        self.assertEqual([item["text_internal"] for item in result["items"]], ["MP 하락", "마감 정리"])
        self.assertIn("MP Materials 상승이라 했으나 -1.84%", log)
        self.assertIsNone(quote_check.drop_reversed(None, "20261223"))


class VariantTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        patcher = patch.dict(os.environ, {"DIGEST_DIR": folder.name})
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("DIGEST_VARIANT", None)
        self.write("digest_us_20261224.json", "now")

    def write(self, name, text, **more):
        doc = {"schema": 1, "market": "us", "trade_date": "20261224", "status": "ok", "items": [{"text_internal": text}], **more}
        (self.folder / name).write_text(json.dumps(doc), encoding="utf-8")

    def text(self):
        doc, self.log = quiet(telegram_digest.load, "us", "20261224")
        return doc["items"][0]["text_internal"]

    def test_the_usual_digest_unless_asked(self):
        self.write("digest_us_ai_20261224.json", "ai")
        self.assertEqual(self.text(), "now")
        os.environ["DIGEST_VARIANT"] = "ai"
        self.assertEqual(self.text(), "ai")
        self.assertIn("20261224 ai", self.log)

    def test_the_usual_digest_stands_in(self):
        os.environ["DIGEST_VARIANT"] = "ai"
        self.assertEqual(self.text(), "now")
        self.assertIn("평소 요약으로 대신함", self.log)
        self.write("digest_us_ai_20261224.json", "ai", status="stale")
        self.assertEqual(self.text(), "now")

    def test_the_prompt_changes_only_on_trial(self):
        context = "[미국]\n<telegram:미국>\n- [B·마감 후·마감 정리] x"
        usual = build_prompt(context, "us", "2026-12-24")
        os.environ["DIGEST_VARIANT"] = "ai"
        self.assertIn("연장 소식", build_prompt(context, "us", "2026-12-24"))
        self.assertNotIn("연장 소식", usual)


if __name__ == "__main__":
    unittest.main()
