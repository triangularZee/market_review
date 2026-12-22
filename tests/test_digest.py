import json
import os
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from gemini_reporter import build_prompt
from modules import telegram_digest as td

RECAP = (
    "한국&중국 마켓 클로징(12월 21일) # 국내 마감 ▶️ Summary · 코스피 5,290.34(+2.72%) · 현대차(+14.86%) 자율주행 협력 "
    "# 중국/홍콩 마감 ▶️ Summary · 상해종합 3,624.26 (+0.12%) · 야오밍바이오 계약 체결 # 주목 할 이벤트 22일 물가 "
    "* 본 리서치 보고서의 저작권은 당사에 있으며"
)


def item(**extra):
    base = {
        "kind": "event", "grade": "A", "segment": "intraday", "usable_as_cause": True,
        "tickers": [{"code": "086390", "name": "유니테스트"}, {"code": "000660", "name": "SK하이닉스"}],
        "text_internal": "유니테스트 단일판매 공급계약 체결",
    }
    return {**base, **extra}


def digest(**extra):
    return {
        "schema": 1, "market": "kr", "trade_date": "20261221", "status": "ok",
        "items": [item(kind="recap", grade="B", segment="after_close", usable_as_cause=False,
                       tickers=[], text_internal=RECAP), item()],
        **extra,
    }


class DigestTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        env = patch.dict(os.environ, {"DIGEST_DIR": self.folder.name})
        env.start()
        self.addCleanup(env.stop)
        for name in ("DIGEST", "DIGEST_GRADES"):
            os.environ.pop(name, None)

    def write(self, content, name="digest_kr_20261221.json"):
        text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
        (Path(self.folder.name) / name).write_text(text, encoding="utf-8")

    def load(self, **kwargs):
        return td.load("kr", "2026-12-21", **kwargs)

    def test_only_a_valid_file_for_the_day_is_used(self):
        self.assertIsNone(self.load())
        for bad in ("{half", "[]", digest(schema=2), digest(trade_date="20261218"), digest(market="us"),
                    digest(status="stale"), digest(items=[]), digest(items=None)):
            self.write(bad)
            self.assertIsNone(self.load())
        self.write(digest(status="partial"))
        self.assertEqual(len(self.load()["items"]), 2)

    def test_switch_turns_it_off(self):
        self.write(digest())
        with patch.dict(os.environ, {"DIGEST": "off"}):
            self.assertIsNone(self.load())

    def test_waits_for_a_late_file_but_not_past_the_deadline(self):
        clock = datetime.now(td.KST)
        until = (clock + timedelta(minutes=2)).strftime("%H:%M")
        past = (clock - timedelta(minutes=2)).strftime("%H:%M")
        real_sleep = td.time.sleep
        with patch.object(td.time, "sleep", lambda _: real_sleep(0.02)):
            threading.Timer(0.1, lambda: self.write(digest())).start()
            self.assertIsNotNone(self.load(wait_until=until))
        with patch.object(td.time, "sleep", side_effect=AssertionError("must not wait")):
            self.assertIsNone(td.load("kr", "2026-12-18", wait_until=past))

    def test_closing_note_is_split_by_country(self):
        korea, china = td.block(digest(), "한국"), td.block(digest(), "중국")
        self.assertIn("현대차(+14.86%)", korea)
        self.assertNotIn("야오밍", korea)
        self.assertIn("야오밍", china)
        self.assertNotIn("유니테스트", china)
        for text in (korea, china):
            self.assertNotIn("저작권", text)
            self.assertNotIn("22일 물가", text)

    def test_each_topic_of_the_closing_note_has_its_own_line(self):
        lines = td.block(digest(), "한국").splitlines()
        self.assertIn("  · 현대차(+14.86%) 자율주행 협력", lines)
        self.assertIn("  · 코스피 5,290.34(+2.72%)", lines)

    def test_company_is_named_only_with_its_change(self):
        text = td.block(digest(), "한국", {"086390": "+6.10%"})
        self.assertIn("[A·장중·원인 후보] 유니테스트(+6.10%): ", text)
        self.assertNotIn("SK하이닉스(", text)

    def test_quotes_from_another_day_are_ignored(self):
        class Response:
            def raise_for_status(self):
                pass

            def json(self):
                return {"datas": [
                    {"itemCode": "000660", "fluctuationsRatio": "-2.80", "localTradedAt": "2026-12-21T16:10:00+09:00"},
                    {"itemCode": "086390", "fluctuationsRatio": "6.10", "localTradedAt": "2026-12-18T16:10:00+09:00"},
                ]}

        with patch.object(td.requests, "get", return_value=Response()):
            self.assertEqual(td.fetch_changes(["000660", "086390"], "20261221"), {"000660": "-2.80%"})

    def test_grade_filter_for_wider_audiences(self):
        with patch.dict(os.environ, {"DIGEST_GRADES": "A"}):
            self.assertNotIn("현대차", td.block(digest(), "한국"))

    def test_copied_bullets_are_removed_and_numbers_kept(self):
        source = "기관은 코스피 코스닥 동반 순매수 외국인은 동반 순매도로 수급이 엇갈리며 지수는 상승 마감했다고 전했다"
        doc = digest(items=[item(text_internal=source)])
        report = f"26.12.21 한국 마감시황\n• {source}\n• 기관 순매수로 상승"
        self.assertEqual(td.drop_copied_lines(report, [doc, None]), "26.12.21 한국 마감시황\n• 기관 순매수로 상승")

    def test_malformed_items_never_break_the_review(self):
        broken = digest(items=[{"tickers": None, "text_internal": 3, "grade": "A"}, "x"])
        self.assertEqual(td.korea_block(broken), "")
        self.assertEqual(td.drop_copied_lines("본문", [broken]), "본문")

    def test_prompt_rules_appear_only_with_digest(self):
        self.assertNotIn("원인 후보", build_prompt("[한국]", "korea"))
        self.assertIn("원인 후보", build_prompt("[한국]" + td.block(digest(), "한국"), "korea"))


if __name__ == "__main__":
    unittest.main()
