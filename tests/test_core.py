import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import requests

import env_loader
import gemini_reporter
from global_market_analyzer import _signed_taiwan_change, _valid_taiwan_ranking
from global_market_analyzer import fetch_all_global_markets
from gemini_reporter import _clean_response, _format_report_date
from news_scraper import _dated_news_query, select_market_news
from modules.korea import _korea_market_date
from modules.korea import collect as collect_korea
from modules.us import _us_market_date
from modules.us import collect as collect_us
from modules.us import summarize_for_prompt as summarize_us
from modules.asia_local_news import headline_direction as local_direction
from modules.asia_local_news import parse_feed, select_local_news
from modules.other import _is_close_report, _news_matches_market, _rank_country_news
from modules.other import _without_source
from modules.other import summarize_for_prompt as summarize_other
from telegram_sender import split_telegram


class FakeGeminiResponse:
    def __init__(self, status_code: int, text: str = "26.05.21 한국 마감시황"):
        self.status_code = status_code
        self._text = text

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(response=self)

    def json(self):
        return {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": self._text,
                            }
                        ]
                    }
                }
            ]
        }


class CoreHelpersTest(unittest.TestCase):
    def test_shanghai_failure_keeps_other_asian_markets_available(self):
        import pandas as pd

        ranking = pd.DataFrame([{"종목명": "Example"}])
        taiwan = ranking.copy()
        taiex = {"date": "2026-12-08"}
        with (
            patch(
                "global_market_analyzer.fetch_market_top_stocks",
                side_effect=[requests.HTTPError("404"), ranking, ranking, ranking],
            ),
            patch("global_market_analyzer.fetch_taiwan_market_data", return_value=(taiwan, taiex)),
        ):
            markets = fetch_all_global_markets()

        self.assertTrue(markets["상해(후강통)"].empty)
        for market in ("심천(선강통)", "홍콩", "일본", "대만"):
            self.assertFalse(markets[market].empty)
        self.assertEqual(markets["대만"].attrs["taiex"], taiex)

    def test_worldstock_ranking_parses_raw_fields_and_merges_us(self):
        def stock(name, value, ratio):
            return {
                "stockName": name,
                "stockNameEng": name,
                "symbolCode": name,
                "closePriceRaw": "10.5",
                "fluctuationsRatioRaw": ratio,
                "accumulatedTradingValue": "표시용",
                "accumulatedTradingValueRaw": value,
                "accumulatedTradingVolumeRaw": "1000",
                "marketValueRaw": "5000",
                "compareToPreviousPrice": {"name": "FALLING" if ratio.startswith("-") else "RISING"},
                "industryCodeType": {"industryGroupKor": "반도체"},
                "currencyType": {"code": "USD"},
                "stockExchangeType": {"nameKor": "나스닥", "code": "NSQ"},
            }

        class Resp:
            def __init__(self, stocks):
                self._stocks = stocks

            def raise_for_status(self):
                pass

            def json(self):
                return {"stocks": self._stocks, "marketStatus": "CLOSE"}

        pages = {
            "NYSE": [stock("A", "300", "1.5")],
            "NASDAQ": [stock("B", "900", "-2.0"), stock("C", "100", "0.5")],
        }

        def fake_get(url, **kwargs):
            exchange, order = url.rstrip("/").split("/")[-2:]
            self.assertEqual(order, "priceTop")
            return Resp(pages[exchange])

        from global_market_analyzer import fetch_market_top_stocks

        with patch("global_market_analyzer.requests.get", side_effect=fake_get):
            df = fetch_market_top_stocks("USA", "ALL", "priceTop", 2)

        self.assertEqual(df["종목명"].tolist(), ["B", "A"])
        self.assertEqual(df.iloc[0]["거래대금"], 900.0)
        self.assertEqual(df.iloc[0]["등락률"], -2.0)
        self.assertEqual(df.iloc[0]["등락"], "▼ 2.00%")
        self.assertEqual(df.iloc[0]["업종"], "반도체")

    def test_worldstock_ranking_raises_when_empty(self):
        class Resp:
            def raise_for_status(self):
                pass

            def json(self):
                return {"stocks": [], "marketStatus": "PREOPEN"}

        from global_market_analyzer import fetch_market_top_stocks

        with patch("global_market_analyzer.requests.get", return_value=Resp()):
            with self.assertRaises(ValueError):
                fetch_market_top_stocks("JPN", "ALL", "quantTop", 100)

    def test_korea_keeps_available_data_when_sector_endpoint_fails(self):
        import pandas as pd

        indicators = pd.DataFrame([{"종목명": "코스피"}])
        exchange = pd.DataFrame([{"통화": "USD"}])
        with (
            patch("modules.korea.fetch_sector_top10", side_effect=requests.HTTPError("404")),
            patch("modules.korea.fetch_exchange_rates", return_value=exchange),
        ):
            data = collect_korea(False, False, indicators)

        self.assertTrue(data["sector_top10"].empty)
        self.assertEqual(data["exchange"].iloc[0]["통화"], "USD")
        self.assertIn("404", data["sector_top10_error"])

    def test_us_keeps_stocks_when_etf_sources_fail(self):
        import pandas as pd

        stocks = pd.DataFrame([{"종목명": "Example"}])
        with (
            patch("modules.us.fetch_market_top_stocks", return_value=stocks),
            patch("modules.etf_flow.requests.get", side_effect=requests.HTTPError("404")),
        ):
            data = collect_us(False, pd.DataFrame(), "2026-10-20")

        self.assertEqual(data["stock_all"].iloc[0]["종목명"], "Example")
        self.assertEqual(data["etf_flow"], "")
        self.assertNotIn("<etf_flow", summarize_us(data))

    def test_a_message_that_must_be_cut_is_cut_between_countries(self):
        rows = [f"• {'가' * 97}" for _ in range(24)]  # 100 characters each with the line break
        text = "\n".join(["제목", "", "[일본]", *rows[:18], "", "[대만]", *rows])
        first, second = split_telegram(text)
        self.assertTrue(first.startswith("제목") and first.endswith(rows[0]) and second.startswith("[대만]\n"))
        self.assertEqual((first.count("가" * 97), second.count("가" * 97)), (18, 24))
        self.assertEqual(split_telegram("\n".join(["제목", "[일본]", *rows])), ["\n".join(["제목", "[일본]", *rows])])
        long = split_telegram("\n".join(["제목", "[일본]", *rows, *rows]))  # one country too long for a message: as before
        self.assertTrue(all(len(part) <= 3900 for part in long) and long[0].count("가" * 97) == 38)

    def test_split_telegram_keeps_chunks_under_limit(self):
        chunks = split_telegram("a" * 5000 + "\n" + "b" * 10)

        self.assertEqual([len(chunk) for chunk in chunks], [3900, 1100, 10])
        self.assertTrue(all(len(chunk) <= 3900 for chunk in chunks))

    def test_clean_response_removes_gemini_preamble(self):
        text = """raw data: 1,899,300,000,000
All numbers match the raw data perfectly.
Let's structure the output exactly as requested.

26.05.21 한국 마감시황

<한 줄 평>
- 테스트 문장
"""

        self.assertEqual(
            _clean_response(text),
            "26.05.21 한국 마감시황\n\n<한 줄 평>\n- 테스트 문장",
        )

    def test_report_date_formats_supported_inputs(self):
        self.assertEqual(_format_report_date("2026-05-21"), "26.05.21")
        self.assertEqual(_format_report_date("20260521"), "26.05.21")
        self.assertEqual(_format_report_date("26.05.21"), "26.05.21")

    def test_env_loader_overrides_non_empty_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text(
                "SAMPLE_KEY=from_file\nEMPTY_VALUE=\n#COMMENT=ignored\n",
                encoding="utf-8",
            )
            with patch.object(env_loader.Path, "resolve", return_value=Path(tmp) / "env_loader.py"):
                os.environ["SAMPLE_KEY"] = "from_env"
                try:
                    env_loader.load_repo_env()
                    self.assertEqual(os.environ["SAMPLE_KEY"], "from_file")
                    self.assertNotIn("EMPTY_VALUE", os.environ)
                finally:
                    os.environ.pop("SAMPLE_KEY", None)
                    os.environ.pop("EMPTY_VALUE", None)

    def test_gemini_retries_retryable_status(self):
        with (
            patch.object(gemini_reporter, "GEMINI_API_KEY", "key"),
            patch.object(gemini_reporter, "GEMINI_MODEL", "gemini-3.8-flash"),
            patch.object(gemini_reporter, "GEMINI_FALLBACK_MODELS", []),
            patch.object(gemini_reporter, "GEMINI_MAX_RETRIES", 1),
            patch.object(gemini_reporter, "GEMINI_RETRY_SLEEP_SECONDS", 0),
            patch.object(
                gemini_reporter.requests,
                "post",
                side_effect=[
                    FakeGeminiResponse(503),
                    FakeGeminiResponse(200),
                ],
            ) as post,
            patch.object(gemini_reporter.time, "sleep"),
        ):
            report = gemini_reporter.generate_report("context", "korea", "2026-05-21")

        self.assertIn("26.05.21", report)
        self.assertEqual(post.call_count, 2)

    def test_gemini_falls_back_on_model_404(self):
        with (
            patch.object(gemini_reporter, "GEMINI_API_KEY", "key"),
            patch.object(gemini_reporter, "GEMINI_MODEL", "gemini-3.8-flash"),
            patch.object(gemini_reporter, "GEMINI_FALLBACK_MODELS", ["gemini-3.5-flash"]),
            patch.object(gemini_reporter, "GEMINI_MAX_RETRIES", 0),
            patch.object(
                gemini_reporter.requests,
                "post",
                side_effect=[
                    FakeGeminiResponse(404),
                    FakeGeminiResponse(200),
                ],
            ) as post,
        ):
            report = gemini_reporter.generate_report("context", "korea", "2026-05-21")

        self.assertIn("26.05.21", report)
        self.assertEqual(post.call_count, 2)
        fallback_payload = post.call_args_list[1].kwargs["json"]
        self.assertEqual(
            fallback_payload["generationConfig"]["thinkingConfig"],
            {"thinkingLevel": "medium"},
        )
        self.assertNotIn("temperature", fallback_payload["generationConfig"])

    def test_helium_thinks_low_and_fallback_keeps_medium(self):
        with (
            patch.object(gemini_reporter, "GEMINI_MODEL", "gemini-helium"),
            patch.object(gemini_reporter, "GEMINI_THINKGLEVEL", "low"),
        ):
            primary = gemini_reporter._generation_config_for_model("gemini-helium")
            fallback = gemini_reporter._generation_config_for_model("gemini-3.8-flash")
        self.assertEqual(primary["thinkingConfig"], {"thinkingLevel": "low"})
        self.assertNotIn("temperature", primary)
        self.assertEqual(fallback["thinkingConfig"], {"thinkingLevel": "medium"})

    def test_gemini_38_uses_medium_thinking_without_temperature(self):
        with patch.object(gemini_reporter, "GEMINI_THINKGLEVEL", "medium"):
            config = gemini_reporter._generation_config_for_model("gemini-3.8-flash")

        self.assertEqual(config["thinkingConfig"], {"thinkingLevel": "medium"})
        self.assertNotIn("temperature", config)

    def test_invalid_cnyes_taiwan_ranking_triggers_fallback(self):
        import pandas as pd

        ranking = pd.DataFrame(
            {
                "종목명": [float("nan")],
                "거래대금(TWD)": [float("nan")],
                "등락": [float("nan")],
            }
        )

        self.assertFalse(_valid_taiwan_ranking(ranking))

    def test_taiwan_change_applies_twse_html_sign(self):
        self.assertEqual(_signed_taiwan_change("<p style= color:green>-</p>", "15.00"), "-15.00")
        self.assertEqual(_signed_taiwan_change("<p style= color:red>+</p>", "3.00"), "3.00")

    def test_news_query_uses_recent_window(self):
        self.assertEqual(_dated_news_query("Taiwan stocks"), "(Taiwan stocks) when:3d")

    def test_news_query_uses_report_date_window(self):
        self.assertEqual(
            _dated_news_query("Taiwan stocks", "2026-08-28"),
            "(Taiwan stocks) after:2026-08-27 before:2026-08-29",
        )

    def test_common_news_selector_requires_same_day(self):
        articles = [
            {
                "title": "Wall Street ends higher as chip shares rally",
                "source": "Reuters",
                "published_date": "2026-09-02",
            },
            {
                "title": "Wall Street ends lower as chip shares slide",
                "source": "Reuters",
                "published_date": "2026-09-03",
            },
        ]

        selected = select_market_news(
            articles,
            ["wall street"],
            ["Reuters"],
            "2026-09-03",
            direction=-1,
        )

        self.assertEqual(len(selected), 1)
        self.assertIn("ends lower", selected[0]["title"])

    def test_common_news_selector_rejects_untrusted_background_story(self):
        selected = select_market_news(
            [{
                "title": "Semiconductor stocks face a complicated outlook",
                "source": "Example Blog",
                "published_date": "2026-09-03",
            }],
            ["semiconductor"],
            ["Reuters"],
            "2026-09-03",
        )

        self.assertEqual(selected, [])

    def test_common_news_selector_does_not_partially_match_source(self):
        selected = select_market_news(
            [{
                "title": "Wall Street gains as yields ease",
                "source": "CNBC TV18",
                "published_date": "2026-09-03",
            }],
            ["wall street"],
            ["CNBC"],
            "2026-09-03",
        )

        self.assertEqual(selected, [])

    def test_common_news_selector_rejects_bare_stock_quote(self):
        selected = select_market_news(
            [{
                "title": "SK하이닉스(000660) - 매일경제 마켓",
                "source": "매일경제 마켓",
                "published_date": "2026-09-03",
            }],
            ["sk하이닉스"],
            ["매일경제 마켓"],
            "2026-09-03",
        )

        self.assertEqual(selected, [])

    def test_explicit_market_dates_are_normalized(self):
        self.assertEqual(_us_market_date("20260903"), "2026-09-03")
        self.assertEqual(_korea_market_date("26.09.03", {}), "2026-09-03")

    def test_market_news_rejects_opposite_direction(self):
        terms = ["taiwan", "taiex"]
        self.assertFalse(_news_matches_market("Taiwan stocks rise at close", terms, -1))
        self.assertTrue(_news_matches_market("Taiwan stocks fall at close", terms, -1))

    def test_market_news_rejects_low_signal_page(self):
        self.assertFalse(
            _news_matches_market("TSMC Stock Price — TSMC Chart", ["tsmc"], -1)
        )

    def test_market_news_rejects_wrong_trading_date(self):
        self.assertFalse(
            _news_matches_market(
                "Taiwan stocks fall at close",
                ["taiwan"],
                -1,
                published_date="2026-08-31",
                market_date="2026-08-28",
            )
        )

    def test_market_news_rejects_mismatched_taiex_change(self):
        self.assertFalse(
            _news_matches_market(
                "Taiwan Stocks Decline as TAIEX Slips 1.57% at Close",
                ["taiwan", "taiex"],
                -1,
                published_date="2026-09-03",
                market_date="2026-09-03",
                market_change_pct=-0.67,
            )
        )

    def test_market_news_rejects_cross_country_headline(self):
        self.assertFalse(
            _news_matches_market(
                "Mainland Chinese investors buy Hong Kong AI stocks",
                ["china", "chinese"],
                0,
                excluded_terms=["hong kong", "hang seng"],
            )
        )

    def test_other_context_marks_missing_news_evidence(self):
        import pandas as pd

        context = summarize_other(
            {"global_indicators": pd.DataFrame(), "markets": {}, "news": {}}
        )

        self.assertIn("<news_evidence:대만> 없음", context)

    def test_country_news_prioritizes_major_same_day_source(self):
        articles = [
            {
                "title": "Taiwan stocks fall at close",
                "source": "Example Blog",
                "published_date": "2026-09-03",
            },
            {
                "title": "TSMC weakness weighs on Taiwan shares at close",
                "source": "Reuters",
                "published_date": "2026-09-03",
            },
        ]

        ranked = _rank_country_news(articles, "대만", "2026-09-03")

        self.assertEqual(ranked[0]["source"], "Reuters")

    def _local(self, title, source, date="2026-12-21"):
        return {"title": f"{title} - {source}", "source": source, "published_date": date}

    def test_local_news_keeps_newsroom_reasons_and_drops_noise(self):
        topics = {"close": [
            self._local("日経平均大引け 3日続伸 956円高の6万1438円", "日本経済新聞"),
            self._local("東証大引け 日経平均は3日続伸 自動車や防衛関連に買い", "日本経済新聞"),
            self._local("日経平均21日大引け＝3日続伸、956円高の6万1438円", "株探"),
            self._local("前場のランキング【値上がり率】", "株探"),
            self._local("日銀利上げで銀行株に買い", "個人ブログ"),
            self._local("東証大引け 日経平均は反落 半導体に売り", "読売新聞"),
            self._local("東証大引け 自動車に買い", "読売新聞", "2026-12-18"),
        ]}
        titles = [a["title"] for a in select_local_news(topics, "일본", "2026-12-21", 1)]
        self.assertEqual(titles[0], "東証大引け 日経平均は3日続伸 自動車や防衛関連に買い")
        self.assertEqual(len(titles), 2)  # one reason headline + one level headline

    def test_local_news_needs_a_market_date(self):
        topics = {"close": [self._local("台股大漲 資安族群領漲", "中央社")]}
        self.assertEqual(select_local_news(topics, "대만", "", 1), [])
        self.assertEqual(len(select_local_news(topics, "대만", "2026-12-21", 1)), 1)

    def test_local_news_drops_other_markets_and_unconfirmed_flow_amounts(self):
        topics = {"flows": [
            self._local("台股撈月重返3萬9關 外資加碼472億、三大法人買超602.88億元", "鉅亨網"),
            self._local("外資強勢買超472億元 台積電領漲", "某部落格"),
            self._local("三大法人買超台股219.96億元", "經濟日報"),
            self._local("〈港股盤後〉恒指收漲 軟體股領漲", "鉅亨網"),
            self._local("台股重挫1612點 外資賣超1073億", "經濟日報"),
        ]}
        titles = [a["title"] for a in select_local_news(topics, "대만", "2026-12-21", 1)]
        self.assertEqual(titles, ["台股撈月重返3萬9關 外資加碼472億、三大法人買超602.88億元"])

    def test_summary_feed_is_parsed_in_market_time_and_preferred(self):
        feed = """<rss xmlns:News="x"><channel><item><title>台股大漲千點 資安股領漲</title>
        <pubDate>Mon,21 Dec 2026 17:41:00  +0800</pubDate>
        <description>&lt;p&gt;外資買超472億元。&lt;/p&gt; 《詳全文...》</description></item>
        <item><title>broken date</title><pubDate>?</pubDate></item></channel></rss>""".encode()
        articles = parse_feed(feed, "ETtoday", "대만")
        self.assertEqual(len(articles), 1)
        self.assertEqual(articles[0]["summary"], "外資買超472億元。")
        self.assertEqual(articles[0]["published_date"], "2026-12-21")
        topics = {"summaries": articles, "close": [self._local("台股收盤大漲千點 資安族群領漲 外資買超", "中央社")]}
        self.assertEqual(select_local_news(topics, "대만", "2026-12-21", 1)[0]["source"], "ETtoday")

    def test_outlet_name_does_not_count_as_market_relevance(self):
        article = {"title": "China tech's rush for Singapore - Nikkei Asia", "source": "Nikkei Asia"}
        self.assertFalse(_news_matches_market(_without_source(article), ["japan", "nikkei"], 1))
        article = {"title": "Nikkei ends higher on chip rally - Nikkei Asia", "source": "Nikkei Asia"}
        self.assertTrue(_news_matches_market(_without_source(article), ["japan", "nikkei"], 1))

    def test_local_direction_does_not_read_yen_moves_as_stock_moves(self):
        self.assertEqual(local_direction("日経平均 956円高"), 1)
        self.assertEqual(local_direction("円安進行、1ドル162円台"), 0)
        self.assertEqual(local_direction("台股重挫500點 外資賣超"), -1)

    def test_close_report_does_not_match_business_closure(self):
        self.assertFalse(
            _is_close_report({"title": "China's biggest lithium mine closes again"})
        )
        self.assertTrue(
            _is_close_report({"title": "China stocks end flat after mixed session"})
        )



class UsSessionTest(unittest.TestCase):
    def test_evening_and_preopen_market_reports_belong_to_the_day_before(self):
        from modules.us import this_session

        def art(title, date):
            return {"title": title, "date": date, "published_date": "2026-12-22"}

        articles = [
            art("Wall St closes higher for fourth straight day", "Tue, 22 Dec 2026 00:04:00 GMT"),  # evening of the 21st
            art("Wall Street wins a fourth day", "Tue, 22 Dec 2026 11:09:00 GMT"),                  # before the open
            art("Gilead shares gain as FDA approves therapy", "Tue, 22 Dec 2026 13:12:00 GMT"),     # company news
            art("S&P 500, Nasdaq end lower on chip curbs", "Tue, 22 Dec 2026 21:27:00 GMT"),
            art("Stocks tumble after late vote", "Wed, 23 Dec 2026 00:30:00 GMT"),                  # still the 22nd there
            {"title": "No date", "published_date": "2026-12-22"},
        ]
        kept = [a["title"][:12] for a in this_session(articles, "2026-12-22")]
        self.assertEqual(kept, ["Gilead share", "S&P 500, Nas", "Stocks tumbl", "No date"])


if __name__ == "__main__":
    unittest.main()
