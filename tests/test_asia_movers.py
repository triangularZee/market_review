import unittest
from datetime import datetime
from unittest.mock import patch

import pandas as pd

import global_market_analyzer as gma
import main
from gemini_reporter import REPORT_START_RE, build_prompt, lines_not_in_note_style
from modules import asia_mover_news as amn
from modules import other

DAY = "2026-12-21"
CLOSE = datetime(2026, 12, 21, 18, 16, tzinfo=amn.KST)


def article(title, source="日本経済新聞", hour=16, day=21):
    return {"title": title, "source": source, "published": datetime(2026, 12, day, hour, tzinfo=amn.KST)}


class MoverNewsTest(unittest.TestCase):
    def setUp(self):
        clock = patch.object(amn, "_now", return_value=CLOSE)
        clock.start()
        self.addCleanup(clock.stop)

    def pick(self, titles, change, names, country="일본", code=""):
        chosen = amn.select_titles(titles, country, DAY, change, names, code)
        return [a["title"] for a in chosen]

    def test_largest_turnover_and_largest_moves_are_picked(self):
        frame = pd.DataFrame({
            "종목명": [f"S{i}" for i in range(12)], "심볼": [str(i) for i in range(12)],
            "등락률": [0.1, -0.2, 1.0, 9.0, -8.0, 0.5, 3.0, 1.9, 0, 0, 0, 5.0],
        })
        self.assertEqual([m["name"] for m in amn.pick_movers(frame)], ["S0", "S1", "S3", "S4", "S11", "S6"])
        self.assertEqual(amn.pick_movers(pd.DataFrame()), [])

    def test_taiwan_price_difference_becomes_percent(self):
        frame = pd.DataFrame({"종목명": ["台積電"], "종목코드": ["2330"], "종가": ["2,195"], "등락": ["70"]})
        self.assertAlmostEqual(amn.pick_movers(frame)[0]["change"], 3.29, places=2)

    def test_reason_must_name_the_stock_and_match_its_move(self):
        titles = [
            article("三菱重工業株が急伸 初の防衛産業戦略決定を好感"),
            article("三菱重工、新型ロケットを発表"),                      # says nothing about the price
            article("三菱重工が反落 防衛費への懸念"),                       # other direction
            article("三菱重工が急伸 15%高、契約を好感"),                    # another day's size
            article("川崎重工が急伸 防衛産業戦略決定を好感"),               # another company
            article("三菱重工が急伸 防衛費拡大を好感", day=18),             # another day
            article("三菱重工が急伸 米国との契約を好感", hour=20),          # after the review is written
        ]
        self.assertEqual(self.pick(titles, 7.84, ["三菱重工業", "三菱重工"]), [titles[0]["title"]])

    def test_china_keeps_only_articles_from_this_session(self):
        def at(title, hour, minute=0):
            found = article(title, "财联社")
            return {**found, "published": found["published"].replace(hour=hour, minute=minute)}

        titles = [
            at("【每日收评】机器人产业链持续活跃，网络安全概念股集体反弹", 1, 59),  # yesterday's, stamped after midnight
            at("A股收评：半导体板块领跌", 14),                                   # a closing report before the close
            at("A股收评：食品饮料板块涨幅居前", 16, 21),
            at("华为算力概念股异动拉升", 14, 30),
        ]
        chosen = amn.select_titles(titles, "중국", DAY)
        self.assertEqual({a["title"] for a in chosen}, {titles[2]["title"], titles[3]["title"]})

    def test_china_headline_about_another_days_index_is_dropped(self):
        down = [-0.59, -1.70, -0.78]
        for title in ("沪指缩量涨0.28%收复10日线，化肥板块活跃", "三大指数缩量震荡涨跌不一，机器人活跃",
                      "A股三大指数全线收涨 网络安全掀涨停潮"):
            self.assertTrue(amn.contradicts_index(title, down), title)
        for title in ("A股收评：三大指数集体下跌，食品饮料板块涨幅居前，36股涨停", "双创指数均跌超3% 算力硬件股集体大跌",
                      "网络安全概念全线爆发", "消费股大涨"):
            self.assertFalse(amn.contradicts_index(title, down), title)
        self.assertFalse(amn.contradicts_index("沪指涨0.28%", [0.2, -0.4]))
        self.assertFalse(amn.contradicts_index("沪指涨0.28%", []))
        self.assertTrue(amn.contradicts_index("三大指数集体下跌", [0.2, 0.4]))

    def test_china_story_reposted_from_the_day_before_is_dropped(self):
        earlier = ["网络安全板块掀涨停潮，背后原因有哪些？", "A股收评：三大指数集体收涨，化肥板块领涨"]
        self.assertTrue(amn.about_another_day("网络安全板块掀涨停潮，背后原因有哪些？", "2026-12-22", earlier))
        self.assertTrue(amn.about_another_day("12月21日A股收评：半导体领涨", "2026-12-22", []))
        self.assertFalse(amn.about_another_day("12月22日A股收评：半导体领跌", "2026-12-22", earlier))
        self.assertFalse(amn.about_another_day(
            "A股收评：三大指数集体下跌，食品饮料板块涨幅居前，36股涨停", "2026-12-22", earlier))

    def test_china_sector_story_needs_a_dated_headline_to_confirm_it(self):
        titles = [article(t) for t in (
            "收评：双创指数均跌超3% 算力硬件股集体大跌", "A股收评：三大指数集体下跌，食品饮料板块涨幅居前",
            "网络安全板块掀涨停潮，背后原因有哪些？", "食品饮料板块逆势走强，多股涨停")]
        kept = [a["title"] for a in amn.confirmed_today(titles)]
        self.assertEqual(kept, [titles[0]["title"], titles[1]["title"], titles[3]["title"]])
        self.assertEqual(amn.confirmed_today([titles[2]]), [])

    def test_market_headlines_for_china_go_through_every_check(self):
        now = [article(t, "财联社", 17) for t in (
            "A股收评：三大指数集体下跌，食品饮料板块涨幅居前", "网络安全板块掀涨停潮，背后原因有哪些？",
            "科创50三连阳收复20日线，半导体产业链分化", "【每日收评】三大指数缩量震荡涨跌不一，机器人产业链活跃")]
        with patch.object(amn, "_search", return_value=now), patch.object(amn, "_search_summaries", return_value=[]), \
                patch.object(amn, "_local_names"):
            news = amn.fetch_mover_news({"상해": pd.DataFrame()}, {"중국": ["상해"]}, DAY, [-0.6, -1.7, -0.8])
        self.assertEqual({a["title"] for a in news["중국"]["market"]}, {now[0]["title"]})

    def test_machine_alerts_and_forums_are_ignored(self):
        titles = [
            article("快手－Ｗ(01024)股價顯著上升11.069%，現價港幣$23.68", "AAstocks"),
            article("快手發佈新模型 股價升逾12%", "股市爆料同學會 - CMoney"),
            article("【1024】快手股價升逾12% Kling動畫盲測榜登頂", "香港經濟日報HKET"),
        ]
        self.assertEqual(self.pick(titles, 12.38, ["快手"], "홍콩", "01024"), [titles[2]["title"]])

    def test_another_company_with_a_longer_name_does_not_count(self):
        titles = [article("記憶體題材 南亞科擴產漲逾4%", "鉅亨網"), article("南亞漲2% 塑膠族群受惠油價", "鉅亨網")]
        self.assertEqual(self.pick(titles, 2.03, ["南亞"], "대만"), [titles[1]["title"]])

    def test_article_with_a_summary_comes_first(self):
        plain = article("啟碁漲停 越南子公司增資", "中央社")
        full = {**article("啟碁亮燈漲停 外資掃貨", "ETtoday"), "summary": "啟碁受惠低軌衛星、AI交換器題材發酵。"}
        self.assertEqual(self.pick([plain, full], 9.92, ["啟碁"], "대만")[0], full["title"])
        news = {"market": [], "movers": [{"name": "WNC", "change": 9.92, "articles": [full]}]}
        self.assertIn("  요약: 啟碁受惠低軌衛星", "\n".join(amn.prompt_lines(news, "대만")))

    def test_missing_summary_is_looked_up_by_headline(self):
        title = "ソフトバンクＧ---大幅続伸、米アンソロピック株高などが刺激材料"
        mine = article(title, "株探", 10)
        found = [
            {**article("日経平均は3日続伸", hour=10), "summary": "別の記事"},
            {**article(title.replace("ソフトバンクＧ", "ソフトバンクG"), hour=10), "summary": "オープンAIの期待感にもつながる"},
        ]
        with patch.object(amn, "_search_summaries", return_value=found):
            amn._add_summary(mine, "일본")
        self.assertEqual(mine["summary"], "オープンAIの期待感にもつながる")

    def test_name_variants_cover_headline_spellings(self):
        self.assertIn("キオクシア", amn.name_variants("キオクシアホールディングス（キオクシア）", "일본"))
        self.assertIn("KOKUSAI ELECTRIC", amn.name_variants("ＫＯＫＵＳＡＩ　ＥＬＥＣＴＲＩＣ（コクサイエレ）", "일본"))
        self.assertIn("ソフトバンクG", amn.name_variants("ソフトバンクグループ（ＳＢＧ）", "일본"))
        self.assertIn("智譜", amn.name_variants("智谱", "홍콩"))
        self.assertIn("快手", amn.name_variants("快手-W", "홍콩"))

    def test_stock_without_a_reason_is_listed_as_such(self):
        news = {"market": [], "movers": [
            {"name": "A", "change": 5.0, "articles": [article("a株が急伸 契約を好感")]},
            {"name": "B", "change": -3.0, "articles": []},
        ]}
        text = "\n".join(amn.prompt_lines(news, "일본"))
        self.assertIn("- A(+5.00%): a株が急伸 契約を好感 [日本経済新聞]", text)
        self.assertIn("B(-3.00%)", text)
        self.assertEqual(amn.prompt_lines(None, "일본"), [])

    def test_search_outage_leaves_every_stock_without_a_reason(self):
        frame = pd.DataFrame({"종목명": ["소프트뱅크"], "심볼": ["9984"], "등락률": [6.88]})
        with patch.object(amn.requests, "get", side_effect=amn.requests.ConnectionError), patch.object(amn.time, "sleep"):
            news = amn.fetch_mover_news({"일본": frame}, {"일본": ["일본"]}, DAY)
        self.assertEqual(news["일본"]["movers"][0]["articles"], [])


class TaiwanExchangeTest(unittest.TestCase):
    ROWS = [["半導體類指數", "1", "+", "1", "3.51", ""], ["資訊服務類指數", "1", "+", "1", "7.16", ""],
            ["電子工業類指數", "1", "+", "1", "3.11", ""], ["運動休閒類指數", "1", "--", "--", "--", ""],
            ["玻璃陶瓷類指數", "1", "-", "1", "-0.20", ""]]

    def test_sector_indices_are_named_and_sorted(self):
        data = {"tables": [{"title": "115年12月21日 價格指數(臺灣證券交易所)", "data": self.ROWS}, {"title": None}]}
        self.assertEqual(gma.parse_taiwan_sectors(data), [("정보서비스", 7.16), ("반도체", 3.51), ("유리·세라믹", -0.2)])

    def test_ranking_of_another_day_is_never_used(self):
        fields = ["證券代號", "證券名稱", "成交股數", "成交金額", "收盤價", "漲跌(+/-)", "漲跌價差"]
        rows = [["2330", "台積電", "1", "900", "2,145.00", "<p style= color:green>-</p>", "50.00"],
                ["0050", "元大台灣50", "1", "950", "90.00", "<p style= color:red>+</p>", "1.00"]]

        class Twse:
            def json(self):
                return {"date": "20261222", "tables": [{"fields": fields, "data": rows}]}

        class Cnyes:
            text = "<option>2026-12-21</option><option>2026-12-18</option>"

        with patch.object(gma.requests, "get", return_value=Twse()):
            today = gma._fetch_taiwan_twse_ranking(5, "2026-12-22")
            self.assertTrue(gma._fetch_taiwan_twse_ranking(5, "2026-12-23").empty)
        self.assertEqual(today["종목명"].tolist(), ["台積電"])
        self.assertAlmostEqual(amn.pick_movers(today)[0]["change"], -2.28, places=2)
        with patch.object(gma.requests, "get", return_value=Cnyes()):
            self.assertTrue(gma._fetch_taiwan_cnyes_ranking(5, "2026-12-22").empty)

    def test_flows_are_used_only_for_the_day_asked(self):
        rows = [["自營商(自行買賣)", "", "", "750,000,000"], ["自營商(避險)", "", "", "250,000,000"], ["投信", "", "", "400,000,000"],
                ["外資及陸資(不含外資自營商)", "", "", "50,558,666,200"], ["合計", "", "", "51,958,666,200"]]

        class Response:
            def json(self):
                return {"date": "20261221", "data": rows}

        with patch.object(gma.requests, "get", return_value=Response()):
            flows = gma.fetch_taiwan_flows("2026-12-21")
            self.assertEqual(gma.fetch_taiwan_flows("2026-12-22"), {})
        self.assertAlmostEqual(flows["외국인"], 505.59, places=2)
        self.assertAlmostEqual(flows["자영상"], 10.0)
        self.assertIn("외국인 +505.6", other._taiwan_exchange_lines({"flows": flows})[0])


class HongKongCloseTest(unittest.TestCase):
    def test_only_closing_reports_of_the_day_count(self):
        def report(title, hour=16, day=21):
            return {**article(title, "中通社", hour, day), "summary": "恒生指數收市報22214點"}

        with patch.object(amn, "_now", return_value=CLOSE):
            self.assertTrue(amn._is_close(report("港股收升208點 AI應用股漲"), DAY))
            for other_report in (report("恒指半日升194點"), report("港股收升208點", 20), report("港股收升208點", day=18),
                                 report("美股｜道指收市升225點")):
                self.assertFalse(amn._is_close(other_report, DAY))


class NoteStyleTest(unittest.TestCase):
    def test_every_review_is_asked_for_note_style(self):
        for region, countries in (("korea", None), ("us", None), ("other", ("중국", "홍콩")), ("other", ("일본", "대만"))):
            self.assertEqual(build_prompt("x", region, DAY, countries).count("개조식으로 통일"), 1)

    def test_other_endings_are_found(self):
        report = "\n".join([
            "26.12.21 미국 마감시황", "• 코스피 5,290.34 (+2.72%)", "• 유니테스트(+6.95%) 상승", "• 장비주 약세. 엔비디아(+0.16%)는 상승 마감.",
            "• 강세를 보였음.", "• 지수가 올랐습니다. 환율은 하락", "• 기대가 거론됨",
        ])
        self.assertEqual(lines_not_in_note_style(report), ["• 강세를 보였음.", "• 지수가 올랐습니다", "• 기대가 거론됨"])


class TwoMessagesTest(unittest.TestCase):
    def test_each_prompt_covers_only_its_countries(self):
        data = {"global_indicators": pd.DataFrame(), "markets": {}, "news": {}}
        context = other.summarize_for_prompt(data, countries=("일본", "대만"))
        self.assertIn("[일본]", context)
        self.assertNotIn("[중국]", context)
        prompt = build_prompt(context, "other", DAY, ("일본", "대만"))
        self.assertIn("개조식", prompt)
        self.assertIn("26.12.21 일본·대만 마감시황", prompt)
        self.assertNotIn("[중국], [홍콩]", prompt)
        self.assertIn("20일 이동평균선", prompt)
        self.assertNotIn("20일 이동평균선", build_prompt("x", "other", DAY, ("중국", "홍콩")))
        self.assertTrue(REPORT_START_RE.search("26.12.21 중국·홍콩 마감시황"))

    def test_one_failed_message_does_not_stop_the_other(self):
        sent = []

        def publish(args, countries, context, digests, closed, people):
            if countries == ("중국", "홍콩"):
                raise RuntimeError("503")
            sent.append(countries)

        jobs = [(("중국", "홍콩"), "a"), (("일본", "대만"), "b")]
        with (
            patch("sys.argv", ["main.py", "--region", "other", "--no-digest"]),
            patch.object(main, "closed_countries", return_value=set()),
            patch.object(main, "collect_asia_contexts", return_value=jobs),
            patch.object(main, "publish", side_effect=publish),
        ):
            with self.assertRaises(SystemExit):
                main.main()
        self.assertEqual(sent, [("일본", "대만")])


if __name__ == "__main__":
    unittest.main()
