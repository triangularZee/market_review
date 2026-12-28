"""Why did this stock move? Local-language headlines for each big Asian mover.

The country headlines explain the index. This module takes the stocks that matter that
day (largest turnover, largest move), looks up their local names and searches Google
News for each one. A stock without a headline that states a reason is listed as such,
so the review reports its move and does not invent a cause.
"""

from __future__ import annotations

import os
import re
import time
import unicodedata
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from datetime import time as time_of_day
from email.utils import parsedate_to_datetime
from html import unescape
from urllib.parse import quote
from zoneinfo import ZoneInfo

import pandas as pd
import requests

from modules.asia_local_news import _cut, _is_repeat, _plain, _tokens

KST = ZoneInfo("Asia/Seoul")
HEADERS = {"User-Agent": "Mozilla/5.0"}
LOCALE = {
    "중국": "hl=zh-CN&gl=CN&ceid=CN:zh-Hans",
    "홍콩": "hl=zh-HK&gl=HK&ceid=HK:zh-Hant",
    "일본": "hl=ja&gl=JP&ceid=JP:ja",
    "대만": "hl=zh-TW&gl=TW&ceid=TW:zh-Hant",
}
# Bing adds the opening sentences: a title alone says two things happened, not that one
# caused the other. Same feed, terms and switch (LOCAL_NEWS_BING=0) as asia_local_news.
# (No mainland edition: Bing answers zh-CN with a web page instead of a feed.)
BING_MARKET = {"홍콩": "zh-HK", "일본": "ja-JP", "대만": "zh-TW"}
# Japan and Taiwan closing headlines already come from asia_local_news.
MARKET_QUERIES = {
    "중국": ("A股 收评", "A股 板块 领涨 OR 领跌 OR 涨停潮"),
    "홍콩": ("港股 收市 恒指 科指 成交", "南向資金 淨買入 港股通", "港股 收評 板塊", "港股 收盘 恒指 板块"),
}
# Closing reports whose first sentences list the sectors and why they moved.
CLOSE_SUMMARIES = {"홍콩": ("恒指 收報 科技指數 成交", "港股 收升 OR 收跌 科指")}
CLOSED = re.compile(r"收市|收報|收升|收跌|收漲|收盤|收評|全日|\d點$")
HONG_KONG = re.compile(r"港股|恒指|恆指|恒生|科指")
# (session opens, closes) in KST. Google stamps many of the previous day's closing reports
# after midnight, so the date alone lets them in. Hong Kong papers keep updating one page
# through the day, so its closing reports carry an earlier time and only the opening counts.
SESSION = {"중국": (time_of_day(10, 30), time_of_day(16, 0)), "홍콩": (time_of_day(10, 30), None)}
CLOSING_REPORT = re.compile(r"收评|收盘|收市|复盘|晚间")
_INDEX = r"沪指|上证指数|上证综指|[三四]大指数|[三四]大股指|主要指数|深成指|创业板|创指|双创|科创50"
INDEX_NAME = re.compile(_INDEX)
INDEX_CLAUSE = re.compile(rf"[^，,。；;！!：:|]*(?:{_INDEX}|A股)[^，,。；;！!|]*")
SECTOR_NAME = re.compile(r"([\u4e00-\u9fffA-Z]{2,8}?)(?:等)?(?:板块|概念|产业链|股|题材)")
INDEX_UP = re.compile(r"[收上飘微]涨|涨[\d.超逾]|收红|飘红|走高|走强|反弹|拉升|收复|齐涨|涨逾")
INDEX_DOWN = re.compile(r"[收下齐]跌|跌[\d.超逾]|收绿|飘绿|走低|走弱|杀跌|跳水|失守|跌破")
SCAN, BY_TURNOVER, BY_MOVE = 20, 2, 5
# A short name that is also the start of another company's name.
LONGER_NAMES = {"南亞": ("南亞科", "南亞電")}
# Pages a machine fills in from trades and prices: block trades, margin balances, large-order tables,
# price alerts, rankings, message boards. 28% of what was found on 12/28, and none of it gives a reason.
MACHINE_MADE = re.compile(
    r"出現大手[買賣][入出]|股價(?:大幅|顯著)?(?:上升|下跌|波動)[\d.]+[%％]|技術圖表形態"
    r"|[龙龍]虎榜|[获獲](?:融资|融資)(?:资金)?[买買]入|大宗交易[:：]|主力(?:资金|复盘)|资金流向|专用席位"
    r"|異動快報|异动快报|盤中速報|注意股[:：]|[買賣]超[\d-]+》|股市爆料同學會|成行注文"
)
WIDE_SCAN, WIDE_TURNOVER = 100, 10  # when the reader is a model and not a word list: every large move, and the whole TOP10
MORE_MOVES = {"홍콩": 8, "대만": 8}
MIN_MOVE = 2.0
TITLES_PER_STOCK = 2
TITLES_PER_MARKET = 6

# Alerts written by machines, forums, price pages, broker calls and advice.
NOISE = re.compile(
    r"大手[買卖賣买]|顯著[上下波]|大幅(?:上升|下跌)[\d.]+%|股價(?:上升|下跌)[\d.]+%|融资(?:买入|余额|融券)|主力资金|资金流向|龙虎榜|持股異動|加碼|減碼"
    r"|同學會|热门话题|熱門話題|排行|ランキング|優勢状況|優勢金額|保有銘柄|パラボリック|均衡表|掲示板|前日に動いた|今日の株価材料|注目銘柄"
    r"|目標価|目標株価|目標價|目标价|評級|评级|予想〔|見通し|展望|預測|预测|可否追|還能追|怎麼看|留意|輪證|牛熊證|轮证|專家|专家|達人|老師|桐谷"
    r"|ETF|0056|0050|00\d{3}A|股票股价|行情_|讨论|明日|来週|下週|下周|盤前|盘前|開盤|开盘|早盤|早盘|前場|寄り付き|スタート|半日"
    r"|上[週周]五|昨日|謎|なぜ|可否|動画|写真|即時新聞|這「|十強|存股|散戶|散户|買點|买点"
)
REASON = re.compile(
    r"南向資金|北水|集體|集体|普遍|造好|低迷|靠前|好感|嫌気|受け|材料|刺激|期待|決定|可決|発表|懸念|警戒|規制|拡大|契約|受注|買収|提携|思惑|円安|円高|増益|減益|上方修正|下方修正|関連|株高|株安"
    r"|受惠|受益|帶動|带动|激勵|題材|题材|概念|訂單|订单|擴產|扩产|發佈|发布|推出|登頂|登顶|居首|合作|簽|签|獲|获|法案|限制|管制|制裁|業績|业绩|營收|营收|財報|财报"
    r"|收購|收购|併購|并购|利好|利多|利空|壓力|压力|承压|暴增|需求|漲停潮|涨停潮|族群|板块|板塊|領漲|领涨|領跌|领跌|走弱|活跃|活躍|爆发|爆發|政策|補貼|补贴"
)
UP = re.compile(
    r"続伸|反発|上昇|急伸|急騰|高い|超高|\d[%％]高|[大暴飆飙][漲涨]|[漲涨](?:逾|超|停|近|[\d.]+[%％])|爆[发發]|急彈|拉升|上漲|上涨|走高|飆|飙|急升|升逾|升[\d.]+[%％]"
)
DOWN = re.compile(r"続落|反落|下落|急落|安い|\d[%％]安|[大暴][跌]|跌(?:逾|超|停|近|[\d.]+[%％])|重挫|下跌|走低|急挫|回軟|走軟|承压|受壓")
PREFERRED = {
    "중국": ("证券时报", "财联社", "上海证券报", "中证网", "中国证券报", "证券日报", "第一财经", "21财经", "每日经济新闻", "中国经济网", "新京报", "格隆汇", "智通财经", "新浪财经", "AAstocks", "证券之星"),
    "홍콩": ("香港經濟日報", "HKET", "etnet", "經濟通", "信報", "明報", "Now", "觀點網", "財華", "AAstocks", "智通", "格隆", "富途"),
    "일본": ("日本経済新聞", "Bloomberg", "ロイター", "Reuters", "株探", "四季報", "Yahoo!ファイナンス", "トレーダーズ", "みんかぶ", "時事", "TBS", "NHK", "dメニュー", "ｄメニュー", "Investing"),
    "대만": ("中央社", "經濟日報", "udn", "工商時報", "鉅亨", "自由財經", "MoneyDJ", "ETtoday", "Yahoo股市", "中時", "理財周刊", "優分析", "永豐金", "東森"),
}
DISCLAIMER = re.compile(r"本內容由人工智能|免責聲明|免责声明")
PERCENT = re.compile(r"(\d+(?:\.\d+)?)\s*%")
BLOCKED_SOURCES = re.compile(r"재경일보|X - |Howl|同學會|雪球|搜狐|手机新浪|Moomoo|BigGo|LIMO|CoinPartner|note", re.I)
# Company names only: enough to match a mainland name against a Hong Kong headline.
TRADITIONAL = str.maketrans(
    "谱药华腾讯国际亚银车龙鹏团电业东长联发汇丰贝壳网康宁创纪蔚来饮农万产险兴紧达医飞乐储讯锋钢铁业",
    "譜藥華騰訊國際亞銀車龍鵬團電業東長聯發匯豐貝殼網康寧創紀蔚來飲農萬產險興緊達醫飛樂儲訊鋒鋼鐵業",
)


def _now() -> datetime:
    return datetime.now(KST)


def _number(value) -> float:
    return pd.to_numeric(str(value).replace(",", "").replace("%", "").strip(), errors="coerce")


def _changes(frame: pd.DataFrame) -> pd.Series:
    """Percent change per row. Taiwan's table gives the price difference instead."""
    if "등락률" in frame.columns:
        return frame["등락률"].map(_number)
    difference = frame["등락"].map(_number)
    if "종가" not in frame.columns or frame["등락"].astype(str).str.contains("%").any():
        return difference
    previous = frame["종가"].map(_number) - difference
    return difference / previous.where(previous != 0) * 100


def pick_movers(frame: pd.DataFrame, by_move: int = BY_MOVE, scan: int = SCAN, by_turnover: int = BY_TURNOVER, least: float = 0.0) -> list[dict]:
    """The largest by turnover plus the largest moves among the most traded stocks. least: one of the
    largest that moved less is left out, because a move under 1% is not explained anyway."""
    if not isinstance(frame, pd.DataFrame) or frame.empty or "종목명" not in frame.columns:
        return []
    if not {"등락률", "등락"} & set(frame.columns):
        return []
    top = frame.head(scan)
    code_col = next((c for c in ("심볼", "종목코드") if c in top.columns), None)
    rows = [
        {"name": str(name).strip(), "code": str(code or "").strip(), "change": float(change)}
        for name, code, change in zip(
            top["종목명"], top[code_col] if code_col else [""] * len(top), _changes(top)
        )
        if str(name).strip() and pd.notna(change)
    ]
    chosen = [row for row in rows[:by_turnover] if abs(row["change"]) >= least]
    for row in sorted(rows, key=lambda r: abs(r["change"]), reverse=True):
        if len(chosen) >= by_turnover + by_move or abs(row["change"]) < MIN_MOVE:
            break
        if row not in chosen:
            chosen.append(row)
    return chosen


def _names_from_tencent(codes: list[str]) -> dict[str, str]:
    """{code: Chinese name} for mainland and Hong Kong codes, in one request."""

    def key(code: str) -> str:
        return f"s_hk{code}" if len(code) == 5 else f"s_{'sh' if code[0] in '69' else 'sz'}{code}"

    response = requests.get(
        "https://qt.gtimg.cn/q=" + ",".join(map(key, codes)), headers=HEADERS, timeout=10
    )
    response.raise_for_status()
    fields = [line.split("~") for line in response.content.decode("gbk", "replace").split(";")]
    return {f[2]: f[1] for f in fields if len(f) > 2}


def _name_from_kabutan(code: str) -> str:
    """'キオクシアホールディングス（キオクシア）' for 285A."""
    response = requests.get(f"https://kabutan.jp/stock/?code={quote(code)}", headers=HEADERS, timeout=10)
    response.raise_for_status()
    found = re.search(r"<title>(.*?)【", response.content.decode("utf-8", "replace"), re.S)
    return unescape(found.group(1)).strip() if found else ""


def name_variants(local_name: str, country: str) -> list[str]:
    """Spellings a headline may use, longest first."""
    text = unicodedata.normalize("NFKC", local_name)
    parts = [p.strip() for p in re.split(r"[()]", text) if p.strip()]
    names = set()
    for part in parts:
        part = re.sub(r"\s*-\s*(?:S?W|KY|R|P|B)\w?$", "", part).rstrip("*")
        names.add(part)
        names.add(re.sub(r"(?:ホールディングス|グループ|株式会社|HD|集团|集團)$", "", part).strip())
        if "グループ" in part:
            names.add(part.replace("グループ", "G"))
    if country == "홍콩":
        names |= {name.translate(TRADITIONAL) for name in names}
    return sorted((n for n in names if len(n) >= 2), key=len, reverse=True)


def _local_names(country: str, movers: list[dict]) -> None:
    """Fill mover['names']; a failed lookup leaves the code as the only search term."""
    found: dict[str, str] = {}
    codes = [m["code"] for m in movers if m["code"]]
    try:
        if country == "대만":
            for mover in movers:
                mover["names"] = name_variants(mover["name"], country)
            return
        elif country == "일본":
            with ThreadPoolExecutor(4) as pool:
                found = dict(zip(codes, pool.map(_name_from_kabutan, codes)))
        elif codes:
            found = _names_from_tencent(codes)
    except (requests.RequestException, UnicodeError) as exc:
        print(f"  [종목 뉴스] {country} 현지 이름 조회 실패: {type(exc).__name__}")
    for mover in movers:
        mover["names"] = name_variants(found.get(mover["code"], ""), country)


def _search(query: str, country: str, date: str, window: str = "") -> list[dict]:
    day = datetime.strptime(date, "%Y-%m-%d")
    window = window or f"after:{day - timedelta(days=1):%Y-%m-%d} before:{day + timedelta(days=1):%Y-%m-%d}"
    url = f"https://news.google.com/rss/search?q={quote(f'{query} {window}')}&{LOCALE[country]}"
    for wait in (2, 0):  # Google answers 503 now and then; one retry is enough
        try:
            response = requests.get(url, headers=HEADERS, timeout=10)
            response.raise_for_status()
            root = ET.fromstring(response.content)
            break
        except (requests.RequestException, ET.ParseError) as exc:
            if not wait:
                print(f"  [종목 뉴스] {country} 검색 실패: {type(exc).__name__}")
                return []
            time.sleep(wait)
    articles = []
    for item in root.iter("item"):
        try:
            published = parsedate_to_datetime(item.findtext("pubDate", "")).astimezone(KST)
        except (TypeError, ValueError):
            continue
        source = item.findtext("source", "").strip()
        title = re.sub(r"\s+", " ", unescape(item.findtext("title", ""))).strip()
        articles.append({
            "title": title.removesuffix(f" - {source}").strip(), "source": source, "published": published,
        })
    return articles


def _search_summaries(query: str, country: str, length: int = 220) -> list[dict]:
    if country not in BING_MARKET or os.environ.get("LOCAL_NEWS_BING", "1") == "0":
        return []
    try:
        response = requests.get(
            "https://www.bing.com/news/search",
            params={"q": query, "format": "rss", "setmkt": BING_MARKET[country], "qft": 'sortbydate="1"'},
            headers=HEADERS, timeout=10,
        )
        response.raise_for_status()
        root = ET.fromstring(response.content)
    except (requests.RequestException, ET.ParseError) as exc:
        print(f"  [종목 뉴스] {country} 요약 검색 실패: {type(exc).__name__}")
        return []
    articles = []
    for item in root.iter("item"):
        fields = {child.tag.rsplit("}", 1)[-1]: child.text for child in item}
        try:
            published = parsedate_to_datetime(fields.get("pubDate") or "").astimezone(KST)
        except (TypeError, ValueError):
            continue
        summary = _plain(fields.get("description"))
        articles.append({
            "title": _plain(fields.get("title")), "source": _plain(fields.get("Source")),
            "published": published, "summary": "" if DISCLAIMER.search(summary) else _cut(summary, length),
        })
    return articles


def _this_session(article: dict, country: str, date: str) -> bool:
    """Published on the day and, where the hours are known, after that session opened."""
    published = article["published"]
    if published.strftime("%Y-%m-%d") != date or published > _now():
        return False
    opens, closes = SESSION.get(country, (None, None))
    if closes and CLOSING_REPORT.search(article["title"]):
        return published.time() >= closes
    return not opens or published.time() >= opens


def confirmed_today(articles: list[dict]) -> list[dict]:
    """Google sometimes stamps an old story with today's time. A headline that states an index
    move was already compared with today's; one that names only a sector counts when such a
    headline names the sector too."""
    dated = [a for a in articles if INDEX_NAME.search(a["title"])]
    said = " ".join(a["title"] for a in dated)
    return [
        a for a in articles
        if a in dated or any(name in said for name in SECTOR_NAME.findall(a["title"]) if name != "A")
    ]


def about_another_day(title: str, date: str, earlier: list[str]) -> bool:
    """Yesterday's story again: it names another date, or the same headline ran before today's open."""
    _, month, day = (int(part) for part in date.split("-"))
    if any((int(m), int(d)) != (month, day) for m, d in re.findall(r"(\d{1,2})月(\d{1,2})日", title)):
        return True
    tokens = _tokens(title)
    return any(
        len(tokens & other) >= 0.8 * max(min(len(tokens), len(other)), 1) for other in map(_tokens, earlier)
    )


def contradicts_index(title: str, moves: list[float]) -> bool:
    """A headline about the mainland indices that cannot be about a day with these moves."""
    if not moves or min(moves) <= 0 <= max(moves):
        return False
    if "涨跌不一" in title and INDEX_CLAUSE.search(title):
        return True
    for clause in INDEX_CLAUSE.findall(title):
        up, down = bool(INDEX_UP.search(clause)), bool(INDEX_DOWN.search(clause))
        if up != down and up != (moves[0] > 0):
            return True
    return False


def select_titles(
    articles: list[dict], country: str, date: str, change: float = 0.0,
    names: list[str] | None = None, code: str = "", limit: int = TITLES_PER_STOCK, judged: bool = True,
) -> list[dict]:
    """Same-day headlines that state a reason. For a stock they must also name it and
    say it moved the way it did: plain company news does not explain a price.
    judged=False leaves what a headline means to the reader and keeps only the checks of form."""
    ranked = []
    for order, article in enumerate(articles):
        title, source = article["title"], article["source"]
        plain = unicodedata.normalize("NFKC", title)
        if not _this_session(article, country, date):
            continue
        if (NOISE if judged else MACHINE_MADE).search(plain) or BLOCKED_SOURCES.search(source):
            continue
        if names is not None:
            folded = plain.casefold()
            for longer in (x for n in names for x in LONGER_NAMES.get(n, ())):
                folded = folded.replace(longer, "")
            by_code = code and re.search(rf"[(\[<【]0*{re.escape(code.lstrip('0'))}(?:\.\w+)?[)\]>】]", plain)
            position = min((folded.find(n.casefold()) for n in names if n.casefold() in folded), default=-1)
            if position < 0 and not by_code:
                continue
        else:
            position = 0
        summary = unicodedata.normalize("NFKC", article.get("summary", ""))
        reasons = len(set(REASON.findall(f"{plain} {summary}")))
        if judged and not reasons:
            continue
        up, down = bool(UP.search(plain)), bool(DOWN.search(plain))
        if judged and change and (up == down or (change > 0) != up):
            continue
        quoted = [abs(float(p) - abs(change)) for p in PERCENT.findall(plain)]
        if judged and change and quoted and min(quoted) > 4:
            continue  # another day's move, or another listing's
        preferred = any(p.casefold() in source.casefold() for p in PREFERRED[country])
        score = (
            (2 * min(reasons, 3) + (2 if up != down else 0) if judged else 0) + (4 if summary else 0) + (3 if preferred else 0)
            + (2 if 0 <= position <= 6 else 0) - order * 0.05
        )
        ranked.append((score, article))
    ranked.sort(key=lambda item: item[0], reverse=True)
    chosen: list[dict] = []
    for _, article in ranked:
        if len(chosen) >= limit:
            break
        if not _is_repeat(article["title"], [c["title"] for c in chosen]):
            chosen.append(article)
    return chosen


def _add_summary(article: dict, country: str, change: float = 0.0) -> None:
    """Look the headline itself up when it came without its opening sentences."""
    if article.get("summary"):
        return
    for found in _search_summaries(article["title"][:60], country):
        same_day = abs((found["published"] - article["published"]).total_seconds()) < 86400
        text = unicodedata.normalize("NFKC", found["summary"])
        up, down = bool(UP.search(text)), bool(DOWN.search(text))
        if change and up != down and (change > 0) != up:
            continue  # a rolling "related news" page about another day
        if found["summary"] and same_day and _is_repeat(found["title"], [article["title"]]):
            article["summary"] = found["summary"]
            return


def _is_close(article: dict, date: str) -> bool:
    title = article["title"]
    return (
        _this_session(article, "홍콩", date) and bool(CLOSED.search(title))
        and bool(HONG_KONG.search(title)) and "美股" not in title
        and "半日" not in title and "午" not in title and not DISCLAIMER.search(article["summary"])
    )


def fetch_mover_news(
    markets: dict, country_markets: dict[str, list[str]], report_date: str = "",
    china_moves: list[float] | None = None, judged: bool = True,
) -> dict[str, dict]:
    """{country: {"movers": [{name, change, articles}], "market": [articles]}}"""
    date = report_date or _now().strftime("%Y-%m-%d")
    movers = {
        country: [
            m for name in names
            for m in (pick_movers(markets.get(name), MORE_MOVES.get(country, BY_MOVE)) if judged else pick_movers(markets.get(name), WIDE_SCAN, WIDE_SCAN, WIDE_TURNOVER, 1.0))
        ]
        for country, names in country_markets.items()
        if country in LOCALE
    }
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda item: _local_names(*item), movers.items()))

    def for_stock(job: tuple[str, dict]) -> None:
        country, mover = job
        terms = [f'"{name}"' for name in mover["names"][:3]]
        if mover["code"] and (country in {"중국", "홍콩"} or not terms):
            terms.append(f'"{mover["code"]}"')
        articles = _search("(" + " OR ".join(terms) + ") 株" if country == "일본" else " OR ".join(terms), country, date) if terms else []
        if mover["names"]:
            full, *rest = mover["names"]
            name = rest[0] if rest and full.startswith(rest[0]) else full
            word = "株" if country == "일본" else "股價"
            articles = _search_summaries(f"{name} {word}", country) + articles
        mover["articles"] = select_titles(
            articles, country, date, mover["change"], mover["names"], mover["code"],
            **({} if judged else {"limit": 2 * TITLES_PER_STOCK, "judged": False}),
        )
        for article in mover["articles"]:
            _add_summary(article, country, mover["change"] if judged else 0.0)

    queries = [(q, c, date) for c in movers for q in MARKET_QUERIES.get(c, ())]
    with ThreadPoolExecutor(8 if judged else 12) as pool:
        stocks = pool.map(for_stock, [(country, m) for country, ms in movers.items() for m in ms])
        pooled = [a for found in pool.map(lambda q: _search(*q), queries) for a in found]
        closing = {
            c: [a for q in CLOSE_SUMMARIES.get(c, ()) for a in _search_summaries(q, c, 420)] for c in movers
        }
        list(stocks)
    market = {}
    for country in movers:  # one paper covers both markets, so sort by what the title is about
        about = [a for a in pooled if bool(HONG_KONG.search(a["title"])) == (country == "홍콩")]
        if country == "중국":
            opens = datetime.combine(datetime.strptime(date, "%Y-%m-%d"), SESSION[country][0], KST)
            earlier = [a["title"] for a in about if a["published"] < opens]
            about = confirmed_today([
                a for a in about
                if _this_session(a, country, date)
                and not contradicts_index(a["title"], china_moves or [])
                and not about_another_day(a["title"], date, earlier)
            ])
        market[country] = (
            select_titles(about, country, date, limit=TITLES_PER_MARKET if judged else 3 * TITLES_PER_MARKET, judged=judged)
            if country in MARKET_QUERIES else []
        )
        full = [a for a in closing[country] if a["summary"] and _is_close(a, date)]
        market[country] = full[:2] + market[country]
    result = {country: {"movers": ms, "market": market[country]} for country, ms in movers.items()}
    print("[종목 뉴스] " + " · ".join(
        f"{country} {sum(bool(m['articles']) for m in ms)}/{len(ms)}종목" for country, ms in movers.items()
    ))
    return result


def prompt_lines(news: dict | None, country: str, display=lambda name: name) -> list[str]:
    """Prompt sections for one country; empty when nothing was collected."""
    if not news:
        return []
    lines = []
    if news.get("market"):
        lines.append(f"\n<news:{country}:현지매체>")
        for a in news["market"]:
            lines.append(f"- {a['title']} [{a['source']}]")
            if a.get("summary"):
                lines.append(f"  요약: {a['summary']}")
    movers = news.get("movers") or []
    if movers:
        lines.append(f"\n<news:{country}:종목별>")
        label = {id(m): f"{display(m['name'])}({m['change']:+.2f}%)" for m in movers}
        for mover in movers:
            if mover.get("articles"):
                titles = " / ".join(f"{a['title']} [{a['source']}]" for a in mover["articles"])
                lines.append(f"- {label[id(mover)]}: {titles}")
                lines += [f"  요약: {a['summary']}" for a in mover["articles"] if a.get("summary")]
        silent = [label[id(m)] for m in movers if not m.get("articles")]
        if silent:
            lines.append("- 움직임만 쓸 종목(다른 재료에 이유가 있으면 그것만 쓰세요): " + ", ".join(silent))
    return lines
