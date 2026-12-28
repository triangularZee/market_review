import contextlib
import io
import json
import os
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pandas as pd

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
        if (clock - timedelta(minutes=3)).date() != (clock + timedelta(minutes=3)).date():
            self.skipTest("a deadline is a time of the same day; midnight is too near")
        until = (clock + timedelta(minutes=2)).strftime("%H:%M")
        past = (clock - timedelta(minutes=2)).strftime("%H:%M")
        real_sleep = td.time.sleep
        with patch.object(td.time, "sleep", lambda _: real_sleep(0.02)):
            threading.Timer(0.1, lambda: self.write(digest())).start()
            self.assertIsNotNone(self.load(wait_until=until))
        with patch.object(td.time, "sleep", side_effect=AssertionError("must not wait")):
            self.assertIsNone(td.load("kr", "2026-12-18", wait_until=past))

    def test_a_failed_selection_waits_for_the_usual_file_and_not_for_itself(self):
        """The AI selection may give up while the usual digest is still being written."""
        self.write({"schema": 1, "market": "kr", "trade_date": "20261221", "status": "failed", "items": []}, "digest_kr_ai_20261221.json")
        soon = datetime.now(td.KST) + timedelta(minutes=2)
        if soon.date() != datetime.now(td.KST).date():
            self.skipTest("midnight is too near")
        waits = []

        def sleep(_):
            waits.append(1)
            self.assertLessEqual(len(waits), 3)
            if len(waits) == 3:  # the usual digest arrives, whole, by a rename
                self.write(digest())

        with patch.dict(os.environ, {"DIGEST_VARIANT": "ai"}), patch.object(td.time, "sleep", side_effect=sleep):
            doc = self.load(wait_until=soon.strftime("%H:%M"))
        self.assertEqual((len(waits), doc["status"]), (3, "ok"))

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

    def changes(self, quotes, charts, codes=("000660", "086390"), date="20261221"):
        class Response:
            def __init__(self, body):
                self.body = body

            def raise_for_status(self):
                pass

            def json(self):
                return self.body

        def get(url, **_):
            if url.startswith(td.PRICE_URL):
                return Response({"datas": quotes})
            return Response(charts[url.split("/item/")[1].split("/")[0]])

        with patch.object(td.requests, "get", side_effect=get):
            return td.fetch_changes(list(codes), date)

    @staticmethod
    def quote(code, price, moved, day="2026-12-21", **extra):
        return {"itemCode": code, "closePrice": price, "compareToPreviousClosePrice": moved,
                "localTradedAt": f"{day}T18:10:00+09:00", **extra}

    def test_change_is_the_regular_close_not_the_after_hours_quote(self):
        ticks = [{"localDateTime": f"20261221{at}00", "currentPrice": p} for at, p in
                 (("1519", 1180000.0), ("1530", 1182000.0), ("1540", 1179000.0), ("1810", 1178000.0))]
        found = self.changes([self.quote("000660", "1,178,000", "-69,000")], {"000660": ticks})
        self.assertEqual(found, {"000660": "-5.21%"})

    def test_later_closing_time_is_respected(self):
        ticks = [{"localDateTime": f"20261221{at}00", "currentPrice": p} for at, p in (("1530", 100.0), ("1630", 110.0))]
        late = self.quote("000660", "112", "12", stockExchangeType={"endTime": "1630"})
        self.assertEqual(self.changes([late], {"000660": ticks}), {"000660": "+10.00%"})

    def test_after_hours_market_does_not_move_the_close(self):
        """At 18:10 the quote names the after-hours market's end: 12/28 SK하이닉스 went out as -4.67%, not -3.74%."""
        ticks = [{"localDateTime": f"20261228{at}00", "currentPrice": p} for at, p in
                 (("1530", 1134000.0), ("1539", 1134000.0), ("1809", 1123000.0))]
        open_late = self.quote("000660", "1,123,000", "-55,000", day="2026-12-28", stockExchangeType={"endTime": "2000"})
        self.assertEqual(self.changes([open_late], {"000660": ticks}, date="20261228"), {"000660": "-3.74%"})

    def test_investor_tables_use_the_same_close(self):
        from modules.korea import _top5_by_investor, use_official_changes

        def frame(who, rows):
            return pd.DataFrame([
                {"일자": "20261228", "투자자": who, "종목명": n, "종목코드": c, "등락률": late, "순매수금액": won} for n, c, late, won in rows
            ])

        investor = {
            "0780_kospi": pd.DataFrame([{"일자": "20261228"}]),
            "0795_kospi_buy": frame("외인", [("SK하이닉스", "000660", "-4.67", 9e10), ("삼성전자", "005930", "-2.50", 8e10)]),
            "0795_kospi_sell": frame("외인", [("LG전자", "066570", "-4.89", -9e10)]),
        }
        with patch.object(td, "fetch_changes", return_value={"000660": "-3.74%", "066570": "-4.39%"}) as asked:
            use_official_changes(investor)
        self.assertEqual(asked.call_args[0], (["000660", "005930", "066570"], "20261228"))
        text = "\n".join(_top5_by_investor(investor))
        self.assertIn("SK하이닉스(+900억원, -3.74%), 삼성전자(+800억원)", text)
        self.assertIn("LG전자(-900억원, -4.39%)", text)
        with patch.object(td, "fetch_changes", side_effect=ValueError), contextlib.redirect_stdout(io.StringIO()):
            use_official_changes(investor)
        self.assertNotIn("%", "\n".join(_top5_by_investor(investor)))

    def test_no_number_when_the_close_or_the_day_is_missing(self):
        quotes = [self.quote("000660", "100", "1"), self.quote("086390", "100", "1", day="2026-12-18")]
        self.assertEqual(self.changes(quotes, {"000660": []}), {})
        self.assertEqual(self.changes(quotes, {"000660": {"error": 1}}), {})

    def test_news_that_never_mentions_a_price_is_not_a_reason(self):
        morocco = item(grade="B", text_internal="모로코, 방산 '40% 자국 생산' 내걸었다. 산업단지 2곳 조성")
        moved = item(grade="B", text_internal="수출 규제 우려에 반도체주 동반 약세")
        view = item(grade="B", text_internal="최근 조정은 2027년 미국 증시 강력한 상승의 발판")
        self.assertNotIn("원인 후보", td.block(digest(items=[view]), "한국"))
        text = td.block(digest(items=[morocco, moved, item()]), "한국")
        self.assertIn("[B·장중·주가 언급 없는 소식] 모로코", text)
        self.assertIn("[B·장중·원인 후보] 수출 규제", text)
        self.assertIn("[A·장중·원인 후보] 유니테스트", text)

    def test_china_and_taiwan_get_only_what_was_picked_for_them(self):
        note = {"kind": "event", "scope": "market", "grade": "B", "segment": "intraday", "usable_as_cause": True,
                "first_seen": "2026-12-21T13:30+09:00", "tickers": []}
        doc = digest(china=[{**note, "text_internal": "중국 플러스 전환, 반도체 견인"},
                            {**note, "scope": "news", "text_internal": "중국 상무부, 대응 조치 경고"}],
                     taiwan=[{**note, "text_internal": "대만가권 4%대로 확대, 안정기금 기대"}])
        china, taiwan, korea = (td.block(doc, c) for c in ("중국", "대만", "한국"))
        self.assertIn("- [B·장중 13:30·원인 후보] 중국 플러스 전환", china)
        self.assertIn("[B·장중·주가 언급 없는 소식] 중국 상무부", china)
        self.assertIn("야오밍", china)
        self.assertEqual(taiwan, "\n<telegram:대만>\n- [B·장중 13:30·원인 후보] 대만가권 4%대로 확대, 안정기금 기대")
        self.assertNotIn("상무부", korea)
        self.assertEqual(td.block(digest(), "대만"), "")

    def test_copied_china_note_is_removed_too(self):
        source = "중국 증시 반도체 컴퓨팅 관련주 급락 미국 칩규제 우려와 연말 자금 이탈 악재 속에 외국인 순매도 지속"
        doc = digest(china=[item(text_internal=source)])
        self.assertEqual(td.drop_copied_lines(f"가\n• {source}", [doc]), "가")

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

    def test_filings_need_a_real_move_and_the_right_time(self):
        def filed(code, name, at, segment, big=False, text="공급계약 체결 — 금액 614억원"):
            return dict(code=code, name=name, filed_at=at, segment=segment, big=big, text=text)

        doc = digest(filings=[
            filed("000001", "가", "2026-12-21T10:00+09:00", "intraday"),
            filed("000002", "나", "2026-12-21T06:50+09:00", "overnight"),
            filed("000003", "다", "2026-12-18T16:48+09:00", "overnight", True),
            filed("000004", "라", "2026-12-21T16:24+09:00", "after_close", True),
            filed("000005", "마", "2026-12-21T16:30+09:00", "after_close"),
            filed("000006", "바", "2026-12-21T11:00+09:00", "intraday", True),
        ])
        changes = {"000001": "+1.20%", "000002": "-3.40%", "000003": "+3.64%", "000004": "+9.00%"}
        lines = [x for x in td.block(doc, "한국", changes).splitlines() if x.startswith("- [공시")]
        self.assertEqual(lines, [
            "- [공시·직전 거래일 마감 뒤 16:48·원인 후보] 다(+3.64%): 공급계약 체결 — 금액 614억원",
            "- [공시·개장 전 06:50·원인 후보] 나(-3.40%): 공급계약 체결 — 금액 614억원",
            "- [공시·마감 후 16:24·원인 아님] 라: 공급계약 체결 — 금액 614억원",
        ])
        for country in ("중국", "대만", "미국"):
            self.assertNotIn("[공시", td.block(doc, country, changes))

    def test_news_on_a_stock_that_hardly_moved_is_not_a_reason(self):
        doc = digest(items=[item()])
        label = lambda changes: td.block(doc, "한국", changes).splitlines()[-1].split("]")[0]
        self.assertIn("원인 아님", label({"086390": "+0.08%", "000660": "-0.42%"}))
        self.assertIn("원인 후보", label({"086390": "+0.08%", "000660": "-3.42%"}))
        self.assertIn("원인 후보", label({}))

    def test_closing_note_uses_the_official_close(self):
        note = item(kind="recap", grade="B", segment="after_close", usable_as_cause=False, tickers=[],
                    text_internal="# 국내 마감 · 게임 강세 - 시프트업(+5.78%), 펄어비스(+2.65%), TIGER 게임TOP10(+2.66%) # 중국 마감 · 펄어비스(+2.65%)",
                    priced={"시프트업": "462870", "펄어비스": "263750"})
        doc = digest(items=[note])
        with patch.object(td, "fetch_changes", return_value={"263750": "+3.00%"}) as prices:
            text = td.korea_block(doc)
        self.assertEqual(set(prices.call_args.args[0]), {"462870", "263750"})
        self.assertIn("시프트업, 펄어비스(+3.00%), TIGER 게임TOP10(+2.66%)", text)
        self.assertIn("시프트업(+5.78%), 펄어비스(+2.65%)", td.block(doc, "한국", {}))

    def test_filings_are_priced_and_broken_ones_are_ignored(self):
        doc = digest(filings=[dict(code="000003", name="다", filed_at="2026-12-21T10:00+09:00",
                                   segment="intraday", big=False, text="자사주 소각 결정 — 8,150억원 규모")])
        with patch.object(td, "fetch_changes", return_value={"000003": "+3.64%"}) as prices:
            self.assertIn("다(+3.64%): 자사주 소각", td.korea_block(doc))
        self.assertIn("000003", prices.call_args.args[0])
        before = td.block(digest(), "한국", {})
        for bad in (None, "x", [None], [{"code": "000003"}], [dict(code="000003", filed_at="어제", text="가")]):
            self.assertEqual(td.block(digest(filings=bad), "한국", {"000003": "+9.00%"}), before)

    def test_prompt_rules_appear_only_with_digest(self):
        self.assertNotIn("원인 후보]", build_prompt("[한국]", "korea"))
        self.assertIn("원인 후보]", build_prompt("[한국]" + td.block(digest(), "한국"), "korea"))


if __name__ == "__main__":
    unittest.main()
