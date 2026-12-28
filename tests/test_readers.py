import contextlib
import io
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import requests

import check_sent
import main
import readers
from modules import asia_local_news, material, structured

NOW = datetime(2026, 12, 29, 18, 11, tzinfo=check_sent.KST)
OWNER = 900001
A, B, C = 100001, 100002, 100003
TOKEN = "123:SECRET"


class Reply:
    def __init__(self, status, body):
        self.status_code, self._body = status, body

    def json(self):
        if self._body is None:
            raise ValueError("not json")
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(response=self)


class FakeTelegram:
    """Remembers who has which message. `trouble` maps a chat to an error text or an exception."""

    def __init__(self, unknown=()):
        self.unknown, self.trouble = set(unknown), {}
        self.chats, self.calls, self.next_id = {}, [], 500

    def post(self, url, json=None, timeout=None):
        method, chat = url.rsplit("/", 1)[1], int(json["chat_id"])
        self.calls.append((method, chat))
        problem = self.trouble.get(chat) if method != "getChat" else None
        if isinstance(problem, Exception):
            raise problem
        if chat in self.unknown:
            problem = "Bad Request: chat not found"
        if problem:
            return Reply(403, {"ok": False, "error_code": 403, "description": problem})
        if method == "sendMessage":
            self.next_id += 1
            self.chats.setdefault(chat, {})[self.next_id] = json["text"]
            return Reply(200, {"ok": True, "result": {"message_id": self.next_id}})
        if method == "deleteMessage":
            if self.chats.get(chat, {}).pop(json["message_id"], None) is None:
                return Reply(400, {"ok": False, "error_code": 400, "description": "Bad Request: message to delete not found"})
        return Reply(200, {"ok": True, "result": True})

    def texts(self, chat):
        return list(self.chats.get(chat, {}).values())

    def notes(self):
        return [t for t in self.texts(OWNER) if t.startswith("[시황 전달]")]


class ReadersTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.now = NOW
        self.telegram = FakeTelegram()
        self.bing_during_collection = []
        for patcher in (
            patch.object(check_sent, "FOLDER", Path(folder.name) / "logs"),
            patch.object(check_sent, "_now", lambda: self.now),
            patch.object(readers.time, "sleep"),
            patch.object(requests, "post", self.telegram.post),
            patch.dict(os.environ, {
                "TELEGRAM_BOT_TOKEN": TOKEN, "TELEGRAM_CHAT_ID": str(OWNER),
                "TELEGRAM_READERS": f"{A}:가, {B}:나 다, {C}:라",
            }),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        os.environ.pop("LOCAL_NEWS_BING", None)

    def run_review(self, region="korea", *flags, closed=()):
        def collect(*_args, **_kwargs):
            self.bing_during_collection.append(os.environ.get("LOCAL_NEWS_BING"))
            return "x" if region != "other" else {"markets": {}, "news": {}}

        out = io.StringIO()
        with (
            patch("sys.argv", ["main.py", "--region", region, "--no-digest", *(flags or ("--send-telegram", "--send-readers"))]),
            patch.object(main, "closed_countries", side_effect=lambda wanted: set(closed) & set(wanted)),
            patch.object(main.other, "collect", side_effect=collect),
            patch.object(main, "fetch_global_indicators", return_value=None),
            patch.object(main, "collect_context", side_effect=collect),
            patch.object(main, "generate_report", side_effect=lambda c, r, d=None, countries=None: "시황 " + "·".join(countries or [r])),
            contextlib.redirect_stdout(out),
        ):
            main.main()
        return out.getvalue()

    # --- who gets what

    def test_everyone_gets_exactly_what_the_owner_got(self):
        self.run_review("korea")
        self.run_review("other")
        reviews = [t for t in self.telegram.texts(OWNER) if t.startswith("시황")]
        self.assertEqual(reviews, ["시황 korea", "시황 중국·홍콩", "시황 일본·대만"])
        for person in (A, B, C):
            self.assertEqual(self.telegram.texts(person), reviews)

    def test_only_the_scheduled_run_reaches_them(self):
        self.run_review("korea", "--send-telegram")
        self.run_review("korea", "--send-readers")
        self.assertEqual({chat for _, chat in self.telegram.calls}, {OWNER})

    def test_a_closed_market_sends_nothing(self):
        self.run_review("korea", closed=["한국"])
        self.assertEqual(self.telegram.calls, [])

    def test_not_started_means_nothing_sent_and_no_note(self):
        self.telegram.unknown = {B}
        out = self.run_review()
        self.assertIn("나 다: 아직 봇에서", out)
        self.assertNotIn(("sendMessage", B), self.telegram.calls)
        self.assertEqual(self.telegram.texts(C), ["시황 korea"])
        self.assertNotIn("나 다", "".join(self.telegram.notes()))

    def test_a_start_noticed_late_still_counts(self):
        self.telegram.unknown = {B}
        with patch.object(readers.time, "sleep", side_effect=lambda _: self.telegram.unknown.clear()):
            self.assertEqual([name for _, name in readers.ready()], ["가", "나 다", "라"])

    def test_the_owner_is_never_a_reader(self):
        os.environ["TELEGRAM_READERS"] = f"{OWNER}:본인,{A}:가"
        self.assertEqual(readers.listed(), [(A, "가")])

    def test_unreadable_list_leaves_the_owner_only(self):
        os.environ["TELEGRAM_READERS"] = f"{A}:가,나"
        out = self.run_review()
        self.assertIn("본인에게만 보냄", out)
        self.assertEqual(self.telegram.texts(OWNER), ["시황 korea"])
        self.assertEqual({chat for _, chat in self.telegram.calls}, {OWNER})

    def test_nobody_gets_a_review_the_owner_did_not(self):
        self.telegram.trouble[OWNER] = "Forbidden: bot was blocked by the user"
        with self.assertRaises(RuntimeError):
            self.run_review()
        self.assertNotIn(("sendMessage", A), self.telegram.calls)

    # --- when something goes wrong

    def test_one_failure_stops_nobody_and_is_told_once(self):
        self.run_review()
        self.assertIn("가: 시황 발송 시작\n나 다: 시황 발송 시작\n라: 시황 발송 시작", self.telegram.notes()[0])
        self.telegram.trouble[B] = "Forbidden: bot was blocked by the user"
        for _ in range(3):
            self.run_review()
        self.assertEqual(len(self.telegram.texts(C)), 4)
        self.assertEqual(self.telegram.notes()[1:], ["[시황 전달]\n나 다: 한국 시황이 가지 않음 (봇을 차단함)"])
        self.telegram.trouble.clear()
        self.run_review()
        self.assertIn("나 다: 다시 정상 발송", self.telegram.notes()[-1])

    def test_no_answer_is_not_sent_twice(self):
        self.telegram.trouble[A] = requests.ReadTimeout("x")
        self.run_review()
        self.assertEqual(self.telegram.calls.count(("sendMessage", A)), 1)
        self.assertIn("가: 한국 시황을 받았는지 확인 필요", self.telegram.notes()[0])

    def test_a_crash_while_passing_on_does_not_undo_the_review(self):
        with patch.object(readers, "deliver", side_effect=KeyError("x")):
            self.assertIn("[전달] 중단", self.run_review())
        self.assertEqual(check_sent.missing("asia"), ["중국·홍콩", "일본·대만"])

    def test_error_never_shows_the_token(self):
        self.telegram.trouble[A] = requests.ConnectionError(f"https://api.telegram.org/bot{TOKEN}/sendMessage")
        with self.assertRaises(readers.TelegramError) as caught:
            readers.call("sendMessage", chat_id=A, text="x")
        self.assertNotIn("SECRET", str(caught.exception))
        self.assertTrue(caught.exception.__suppress_context__)

    # --- the structured review

    def run_structured(self, region, broken=(), prepare_fails=False, flags=("--send-telegram", "--send-readers"), thin=(), spoiled="", closed=()):
        """broken: countries whose message the model fails to answer. thin: countries where one of two
        lines is spoiled. Returns what was printed and,
        for every digest that was read, which variant was asked for."""
        read, groups = [], {"korea": [["한국"]], "us": [["미국"]], "other": [["중국", "홍콩"], ["일본", "대만"]]}[region]

        def review(countries):
            sections = []
            for country in countries:
                section = material.new_section(country, "2026-12-29")
                material.quote(section, "가나전자", 3.0, "종목")
                material.source(section, "N", "기사", "가나전자, 신제품 공개에 상승")
                sections.append(section | {"before": ["주요 지수:", "• 지수 1 (+1.00%)"]})
            return {"title": f"새 방식 {'·'.join(countries)}", "date": "2026-12-29", "sections": sections}

        def prepare(*_):
            if prepare_fails:
                raise requests.ConnectionError("down")
            return [review(open_ones) for countries in groups if (open_ones := [c for c in countries if c not in closed])]

        def ask(one):
            if set(broken) & {s["country"] for s in one["sections"]}:
                raise RuntimeError("503")
            because = lambda s: {"names": ["가나전자"], "direction": "up", "reason": "신제품 공개", "stated": True, "sources": list(s["sources"])}
            say = lambda s, text: {"text": text, "up": [], "down": [], "sources": list(s["sources"])}
            return {"sections": [{
                "country": s["country"], "summary": [say(s, "신제품 기대에 매수세 유입")], "reasons": [because(s)],
                "flow": [say(s, spoiled if s["country"] in thin else "전자 업종 강세")],
            } for s in one["sections"]]}

        def load(market, *_):
            read.append((market, os.environ.get("DIGEST_VARIANT")))
            return {"market": market, "trade_date": "20261229", "items": []}

        out = io.StringIO()
        with (
            patch.dict(os.environ, {"DIGEST_VARIANT": "ai"}),
            patch("sys.argv", ["main.py", "--region", region, "--structured", *flags]),
            patch.object(main, "closed_countries", return_value=set(closed)),
            patch.object(main.telegram_digest, "load", side_effect=load),
            patch.object(material, "prepare", side_effect=prepare),
            patch.object(structured, "ask", side_effect=ask),
            patch.object(main.other, "collect", return_value={"markets": {}, "news": {}}),
            patch.object(main, "fetch_global_indicators", return_value=None),
            patch.object(main, "collect_context", return_value="x"),
            patch.object(main, "generate_report", side_effect=lambda c, r, d=None, countries=None: "옛 방식 " + "·".join(countries or [r])),
            contextlib.redirect_stdout(out),
        ):
            try:
                main.main()
            except SystemExit as exc:
                self.assertFalse(exc.code)
        return out.getvalue(), read

    def firsts(self, person):
        return [text.splitlines()[0] for text in self.telegram.texts(person) if "방식" in text.splitlines()[0]]

    def test_structured_reviews_reach_everyone_and_are_recorded(self):
        self.run_structured("korea")
        self.run_structured("other")
        for person in (OWNER, A, B, C):
            self.assertEqual(self.firsts(person), ["새 방식 한국", "새 방식 중국·홍콩", "새 방식 일본·대만"])
            whole = [text for text in self.telegram.texts(person) if text.startswith("새 방식")]
            self.assertEqual(whole, [text for text in self.telegram.texts(OWNER) if text.startswith("새 방식")])
        self.assertIn("• 신제품 공개에 가나전자(+3.00%) 상승", self.telegram.texts(A)[0])
        self.assertEqual(check_sent.missing("asia"), [])

    def test_a_failed_one_goes_out_the_usual_way_with_the_usual_digest(self):
        """The AI selection lists every market together: read the usual way, posts about China and
        Japan would have become Korean news (12/28: 14 of 18)."""
        _, read = self.run_structured("other", broken=["대만"])
        self.assertEqual(self.firsts(A), ["새 방식 중국·홍콩", "옛 방식 일본·대만"])
        self.assertEqual(read, [("kr", "ai"), ("kr", "")])
        self.assertEqual(self.firsts(OWNER), self.firsts(A))

    def test_too_little_left_after_the_checks_goes_out_the_usual_way(self):
        """The checks run first and the count comes after them, so an emptied review is never sent."""
        for spoiled in ("재료 HN1 에 따르면 강세", "시세표 기준 강세"):
            self.telegram.chats.clear()
            self.run_structured("other", thin=["홍콩"], spoiled=spoiled)
            self.assertEqual(self.firsts(A), ["옛 방식 중국·홍콩", "새 방식 일본·대만"][::-1] if self.firsts(A)[0].startswith("새") else ["옛 방식 중국·홍콩", "새 방식 일본·대만"])
            self.assertEqual(self.firsts(OWNER), self.firsts(A))

    def test_a_closed_market_does_not_count_as_an_empty_one(self):
        """12/31: Japan and Korea are closed, Taiwan is not. The open one goes out the new way."""
        self.run_structured("other", closed=["한국", "일본"])
        self.assertEqual(self.firsts(A), ["새 방식 중국·홍콩", "새 방식 대만"])
        self.assertTrue(self.telegram.texts(A)[-1].endswith("[일본] 휴장"))
        self.assertEqual(check_sent.missing("asia"), ["한국"])  # its own run records the closed day
        self.telegram.chats.clear()  # and when the open one fails, only that country is written the usual way
        self.run_structured("other", closed=["한국", "일본"], broken=["대만"])
        self.assertEqual(self.firsts(A), ["새 방식 중국·홍콩", "옛 방식 대만"])
        self.assertTrue(self.telegram.texts(A)[-1].endswith("[일본] 휴장"))

    def test_nothing_collected_means_everything_the_usual_way(self):
        self.run_structured("other", prepare_fails=True)
        self.run_structured("korea", prepare_fails=True)
        self.assertEqual(self.firsts(B), ["옛 방식 중국·홍콩", "옛 방식 일본·대만", "옛 방식 korea"])

    def test_structured_sends_nothing_unless_asked(self):
        self.run_structured("korea", flags=())
        self.run_structured("korea", flags=("--send-telegram", "--send-readers", "--print-context"))
        self.assertEqual(self.telegram.chats, {})

    # --- Bing

    def test_bing_stays_on_when_somebody_else_reads(self):
        """The owner's decision of 2026-12-29; until then it went off by itself."""
        self.run_review()
        self.assertEqual(self.bing_during_collection, [None])
        feeds = [url for feeds in asia_local_news.SUMMARY_FEEDS.values() for _, url in feeds]
        self.assertTrue(any("bing.com" in url for url in feeds))

    def test_bing_setting_in_env_wins(self):
        os.environ["LOCAL_NEWS_BING"] = "0"
        self.run_review()
        self.assertEqual(self.bing_during_collection, ["0"])

    # --- taking a review back

    def recall(self, *args):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            readers.recall(*args)
        return out.getvalue()

    def test_recall_takes_back_one_review_from_the_readers(self):
        self.run_review("korea")
        self.run_review("other")
        self.telegram.chats[B].clear()  # one of them deleted it already
        self.assertEqual(self.recall("한국").count("지움"), 3)
        self.assertEqual(self.telegram.texts(A), ["시황 중국·홍콩", "시황 일본·대만"])
        self.assertIn("시황 korea", self.telegram.texts(OWNER))
        self.assertIn("지울 글이 없음", self.recall("한국"))

    def test_recall_after_48_hours_says_so(self):
        self.run_review()
        self.now = NOW + timedelta(hours=49)
        self.assertIn("48시간이 지나", self.recall("한국", "2026-12-29"))
        self.assertEqual(self.telegram.texts(A), ["시황 korea"])


if __name__ == "__main__":
    unittest.main()
