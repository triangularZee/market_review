"""Articles that say why a stock moved in Asia. The texts here are made up."""
import contextlib
import io
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pandas as pd
import requests

from modules import asia_reasons as reasons, material, stock_headlines
from modules.asia_mover_news import pick_movers, select_titles

DAY = "2026-12-28"


class Reply:
    def __init__(self, data=None, text=""):
        self.data, self.text = data, text

    def json(self):
        if isinstance(self.data, Exception):
            raise self.data
        return self.data


def stock(name, change, day=DAY, value=9e12):
    return {"stockName": name, "industryCodeType": {"industryGroupKor": "음식료"}, "fluctuationsRatio": str(change), "localTradedAt": f"{day}T15:30:00+09:00", "marketValueKrwRaw": str(value)}


def quiet(function, *args):
    with contextlib.redirect_stdout(io.StringIO()):
        return function(*args)


def at(hour, minute=0):
    return datetime(2026, 12, 28, hour, minute, tzinfo=reasons.KST)


class JapanTest(unittest.TestCase):
    PAGE = (
        '<p>■밖의 글 &lt;1111&gt; 1円 +1 円 (+1.0％) 本日終値 x</p><div class="body">머리 ■<b>가나</b> &lt;<a>2871</a>&gt; 2,625円 +320.5 円 (+13.9％) 本日終値 東証'
        '　가나が大幅高。이유가 있다。</div><div>■다라 &lt;219A&gt; 700円 -50 円 (-6.7％) ストップ安 本日終値 다라が急落。</div> ■종목이 아닌 문단 </article>■뒤 &lt;2222&gt; 1円 (+1.0％) 本日終値 y'
    )

    def test_reads_code_change_and_text_of_each_pick(self):
        self.assertEqual(reasons.parse_picks(self.PAGE), [("2871", 13.9, "東証 가나が大幅高。이유가 있다。"), ("219A", -6.7, "다라が急落。")])
        self.assertEqual(reasons._opening("첫 문장이다。" * 3 + "끝나지 않은 문장", 24), "첫 문장이다。" * 3)

    def test_only_the_days_pages_and_closes_both_sites_agree_on(self):
        link = '<a href="/news/marketnews/?{}b=n{}">話題株ピックアップ【{}】（1）</a>'.format
        listing = link("category=9&amp;", "202612280763", "夕刊") + link("", "202612280763", "夕刊") + link("", "202612250700", "夕刊") + link("", "202612280400", "昼刊")
        read = []

        def get(url, **params):
            read.append((url, params))
            if "naver" in url:
                return Reply({"2871.T": stock("니치레이", 13.91), "219A.T": stock("하트시드", 3.2)}[url.split("/")[-2]])
            return Reply(text=listing if "category" in params else self.PAGE)

        with patch.object(reasons, "_get", side_effect=get), patch.object(reasons.time, "sleep") as pause:
            stories = quiet(reasons.fetch, "일본", DAY)
        self.assertEqual([p for _, p in read if "b" in p], [{"b": "n202612280763"}])
        pause.assert_called_once_with(3)  # what the site asks for between requests
        self.assertEqual([(s["codes"], s["quotes"]) for s in stories], [(["2871"], {"2871": ("니치레이", 13.91, "음식료")}), (["219A"], {})])

    def test_close_of_another_day_or_a_small_company_is_not_used(self):
        rows = {"1.T": stock("가", 1.0), "2.T": stock("나", 1.0, "2026-12-25"), "3.T": stock("다", 1.0, value=1e10), "4.T": ValueError("no json")}
        with patch.object(reasons, "_get", side_effect=lambda url, **_: Reply(rows[url.split("/")[-2]])):
            self.assertEqual(reasons.closes({k[0]: k for k in rows}, DAY), {"1": ("가", 1.0, "음식료")})


class GreaterChinaTest(unittest.TestCase):
    def feed(self, *rows):
        data = [{"title": t, "publishAt": int(at(*when).timestamp()), "content": f"&lt;p&gt;{body}&lt;/p&gt;", "stock": codes} for t, when, body, codes in rows]
        return Reply({"items": {"data": data, "last_page": 1}})

    def test_closing_note_first_and_no_lists_or_other_hours(self):
        rows = (
            ("〈焦點股〉甲漲停", (12, 11), "甲(6584-TW)出貨。", ["6584", "US-NVDA"]),
            ("〈ETF成分股調整〉", (12, 20), "名單", [str(n) for n in range(2300, 2310)]),
            ("乙法說", (13, 0), "乙公司", ["2330"]), ("丙", (18, 45), "收盤後很久", ["2330"]), ("沒有代碼", (12, 0), "x", []),
            ("〈台股盤後〉收黑", (14, 40), "大盤下跌。", []),
        )
        quotes = [
            {"SecuritiesCompanyCode": "6584", "CompanyName": "南俊國際", "Close": "314.50", "Change": "+28.50 ", "Date": "1151228"},
            {"SecuritiesCompanyCode": "2330", "CompanyName": "x", "Close": "1", "Change": "0.5", "Date": "1151228"},
        ]
        with patch.object(reasons, "_get", side_effect=lambda url, **_: Reply(quotes) if "tpex" in url else self.feed(*rows)):
            stories = quiet(reasons.fetch, "대만", DAY)
        self.assertEqual([s["text"].split(" — ")[0] for s in stories], ["〈台股盤後〉收黑", "〈焦點股〉甲漲停", "乙法說"])
        self.assertTrue(stories[0]["tag"].startswith("마감 정리"))
        self.assertEqual([(s["codes"], s["focus"]) for s in stories], [([], False), (["6584"], True), (["2330"], False)])
        self.assertEqual({k: (n, round(c, 2)) for k, (n, c) in stories[1]["quotes"].items()}, {"6584": ("南俊國際", 9.97)})
        self.assertEqual(stories[2]["quotes"], {})  # looked up only for a story about a stock's move
        quotes[0]["Date"] = "1151225"
        with patch.object(reasons, "_get", side_effect=lambda url, **_: Reply(quotes) if "tpex" in url else self.feed(*rows)):
            self.assertEqual(quiet(reasons.fetch, "대만", DAY)[1]["quotes"], {})

    def test_headlines_of_moves(self):
        def search(query, edition, date, window):
            self.assertEqual(window, "when:2d")
            title = lambda text, when, source="AASTOCKS.com": {"title": text, "source": source, "published": at(*when)}
            return [
                title("港股異動丨乳製品股走低，消費情緒差財經新聞Financial News", (12, 41)), title("港股異動丨乳製品股走低，消費情緒差", (12, 50)),
                title("港股異動 | 中興通訊(00763)跌超4% 發股攤薄", (16, 45)), title("港股收評：恒指跌", (16, 45)), title("A股异动丨网安股走强，黑客攻击_股市_新浪", (11, 7)),
                title("港股異動 | 開市前的消息", (8, 0)),
            ]

        with patch.object(reasons, "_search", side_effect=search), patch.object(reasons, "cnyes", side_effect=requests.ConnectionError), \
                patch("modules.asia_mover_news._now", return_value=at(18, 30)), \
                patch.object(reasons, "_get", side_effect=lambda url, **_: Reply({"0763.HK": stock("ZTE", -4.1)}[url.split("/")[-2]])):
            hong_kong, china = quiet(reasons.fetch, "홍콩", DAY), quiet(reasons.fetch, "중국", DAY)
        self.assertEqual([s["text"] for s in hong_kong], ["港股異動丨乳製品股走低，消費情緒差", "港股異動 | 中興通訊(00763)跌超4% 發股攤薄"])  # the note could not be read
        self.assertEqual(hong_kong[1]["quotes"], {"00763": ("ZTE", -4.1, "음식료")})
        self.assertEqual([s["text"] for s in china], ["A股异动丨网安股走强，黑客攻击"])

    def test_nothing_breaks_when_a_source_is_down(self):
        with patch.object(reasons, "_get", side_effect=requests.ConnectionError), patch.object(reasons, "_search", return_value=[]):
            for country in ("중국", "홍콩", "일본", "대만"):
                self.assertEqual(quiet(reasons.fetch, country, DAY), [])


class SectionTest(unittest.TestCase):
    def test_stories_bring_their_stocks_into_the_table(self):
        frame = pd.DataFrame([{"종목코드": "2330", "종목명": "台積電", "종가": "1,000", "등락": "-10", "거래대금(TWD)": "9,000"}])
        frame.attrs["listed"] = {"4938": ("和碩", "86", "4.1"), "1111": ("無名", "10", "1"), "2330": ("台積電", "1,000", "-10")}
        story = lambda text, codes, quotes=None, focus=False: {"tag": "종목 기사 鉅亨網 12:11", "text": text, "codes": codes, "quotes": quotes or {}, "focus": focus}
        stories = [
            story("〈焦點股〉和碩大漲 — 車用", ["4938"], focus=True), story("和碩開會", ["4938"]), story("〈焦點股〉無名漲停", ["1111"], focus=True),
            story("南俊漲停", ["6584"], {"6584": ("NAN JUEN", 9.97)}), story("不認識的公司", ["9999"]), story("〈台股盤後〉收黑", []),
        ]
        data = {"markets": {"대만": frame}, "movers": {"대만": {"movers": [{"name": "台積電", "change": -1.0, "articles": [
            {"title": "〈焦點股〉和碩大漲", "source": "Anue鉅亨"}, {"title": "台積電法說會", "source": "UDN"}]}], "market": []}}}
        with patch.object(material, "taiwan_names", return_value={"和碩": "Pegatron", "업종:和碩": "컴퓨터·주변기기"}), contextlib.redirect_stdout(io.StringIO()):
            section = material.asia_section("대만", data, None, DAY, stories)
        stocks = {name: q["change"] for name, q in section["quotes"].items() if q["kind"] == "종목"}
        self.assertEqual({k: stocks[k] for k in ("Pegatron", "NAN JUEN")}, {"Pegatron": 5.01, "NAN JUEN": 9.97})
        self.assertEqual(len(stocks), 3)  # and TSMC; one without a readable name stays out
        texts = [(item["text"], item["about"]) for item in section["sources"].values()]
        self.assertEqual([t for t, _ in texts], ["〈焦點股〉和碩大漲 — 車用", "和碩開會", "南俊漲停", "〈台股盤後〉收黑", "台積電法說會"])  # one of them told once
        self.assertEqual(texts[0][1], ["Pegatron"])
        self.assertEqual((section["quotes"]["Pegatron"]["industry"], "industry" in section["quotes"]["NAN JUEN"]), ("컴퓨터·주변기기", False))


    def test_last_name_lists_stand_in_for_one_that_does_not_answer(self):
        lists = {"openapi.twse": Reply([{"公司簡稱": "和碩", "英文簡稱": "Pegatron", "產業別": "25"}]), "tpex": Reply([{"CompanyAbbreviation": "南俊國際", "Symbol": "NAN JUEN", "SecuritiesIndustryCode": "5"}])}
        for reply in lists.values():
            reply.raise_for_status = lambda: None

        def get(url, down=(), **_):
            key = next(k for k in lists if k in url)
            if key in down:
                raise requests.ReadTimeout
            return lists[key]

        both = {"和碩": "Pegatron", "南俊國際": "NAN JUEN", "업종:和碩": "컴퓨터·주변기기", "업종:南俊國際": "기계"}
        with tempfile.TemporaryDirectory() as folder, patch.object(material, "NAMES_READ", Path(folder) / "logs" / "names.json"):
            for down in ((), ("tpex",), ("openapi.twse", "tpex")):
                with patch.object(material.requests, "get", side_effect=lambda url, **k: get(url, down)):
                    self.assertEqual(quiet(material.taiwan_names), both, down)


class NoiseTest(unittest.TestCase):
    """What a machine wrote goes, by its form; the same subject written by a newsroom stays."""
    MADE = (
        "某某集團(00100)出現大手賣出1.97萬股，成交價$260.0", "某某(02513)股價顯著下跌11.04%，現價港幣$419.0", "《AI》某某出現「杯柄突破」技術圖表形態",
        "某某(688256.SH)：12月25日获融资买入3.53亿元融资余额125.20亿元", "某某(002212)龙虎榜数据(12-28)", "大宗交易：某某成交257.48万元（12-28）",
        "今日主力复盘，7.69亿元流入某某", "盤中速報 - 某某(2464)股價拉至漲停", "《電機股》注意股：某某 近5日漲18.64%", "《投信買超7-4》某某(1488)", "3037 某某- 明天準備拉漲停- 股市爆料同學會",
    )
    WRITTEN = (
        "某某午後跌超5% 設備維保限制趨嚴", "某某获机构增持，融资扩产消息推动股价走强", "三大法人買賣超 – 外資買超某某，法人合計買超26.31億元", "資安股漲勢太猛 某某進38檔注意股名單",
        "某某股價重返5千元 小摩重申目標價", "某某盤中勁揚 打入北美供應鏈",
    )

    def titles(self, judged):
        articles = [{"title": t, "source": "某報", "published": at(12, n)} for n, t in enumerate(self.MADE + self.WRITTEN)]
        with patch("modules.asia_mover_news._now", return_value=at(18, 30)):
            return [a["title"] for a in select_titles(articles, "대만", DAY, names=["某某"], limit=99, judged=judged)]

    def test_machine_made_pages_are_left_out(self):
        found = self.titles(judged=False)
        self.assertEqual([t for t in self.MADE if t in found], [])
        self.assertEqual([t for t in self.WRITTEN if t not in found], [])

    def test_a_move_under_one_percent_is_not_searched(self):
        frame = pd.DataFrame([{"종목명": n, "종목코드": n, "등락률": c} for n, c in (("가", 0.0), ("나", -0.99), ("다", 1.0), ("라", 1.9), ("마", -2.1), ("바", 0.5))])
        self.assertEqual([m["name"] for m in pick_movers(frame, 100, 100, 3, 1.0)], ["다", "마"])
        self.assertEqual([m["name"] for m in pick_movers(frame, 100, 100, 3)], ["가", "나", "다", "마"])  # the usual review as before

    def test_one_headline_found_for_two_stocks_is_told_once(self):
        section = material.new_section("대만", DAY)
        for name in ("가전자", "나전자", "가전자"):
            material.stock_story(section, "종목 기사 某報", "同一則 新聞！", "", name)
        material.stock_story(section, "종목 기사 某報", "同一則新聞 續報", "", "다전자")
        self.assertEqual([(s["text"], s["about"]) for s in section["sources"].values()], [("同一則 新聞！", ["가전자", "나전자"]), ("同一則新聞 續報", ["다전자"])])


class ClosedTest(unittest.TestCase):
    def test_a_closed_country_has_no_section_at_all(self):
        seen = []
        section = lambda country, *_: seen.append(country) or material.new_section(country, DAY)
        with patch.object(material.other, "collect", return_value={}), patch("naver_scraper.fetch_global_indicators", return_value=None), \
                patch.object(material.asia_reasons, "fetch", return_value=[]) as fetch, patch.object(material, "asia_section", side_effect=section), \
                patch.object(material.sector_trend, "compare", return_value=lambda: []):
            whole = lambda closed: [[s["country"] for s in r["sections"]] for r in material.prepare("other", DAY, {}, closed)]
            self.assertEqual(whole({"한국", "일본"}), [["중국", "홍콩"], ["대만"]])
            self.assertEqual(whole({"중국", "홍콩"}), [["일본", "대만"]])
            self.assertEqual([call.args[0] for call in fetch.call_args_list], ["중국", "홍콩", "대만", "일본", "대만"])


class HeadlineTest(unittest.TestCase):
    def test_yesterday_is_searched_like_today(self):
        class Now(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 12, 29, 0, 20, tzinfo=tz)

        with patch.object(stock_headlines, "datetime", Now):
            ask = lambda day: stock_headlines.queries(["삼성전자"], datetime(2026, 12, day), "한국")[0]
            self.assertEqual([ask(29).split()[-1], ask(28).split()[-1]], ["when:1d", "when:2d"])
            self.assertIn("after:2026-12-24", ask(24))


if __name__ == "__main__":
    unittest.main()
