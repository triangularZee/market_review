# market_review

Compact Telegram-ready market review.

## Modules

1. `modules/korea.py` - Korea market, KRX public data, Naver data, news
2. `modules/us.py` - US stocks; `modules/etf_flow.py` - US ETF gains, losses and turnover against the 20-day average
3. `modules/other.py` - China, Hong Kong, Japan, Taiwan
4. `modules/sector_trend.py` - every market: industries and large stocks at a 52-week closing high, strongest and weakest industries of the last month; in the Korean and the US review also the industries at a high or a low in several markets at once (names in `modules/industries.py`)

Kiwoom is intentionally excluded.

## Environment

Keep secrets in `.env` or environment variables:

```text
GOOGLE_AI_API_KEY=...
TELEGRAM_BOT_TOKEN=...
TELEGRAM_CHAT_ID=...
TELEGRAM_READERS=123456789:name,987654321:name   # optional, see "Other readers"
KOREA_CLOSES_DIR=...   # optional: folder with universe.csv and closes.csv, a year of the exchange's own closes; without it Yahoo's are used
```

Telegram variables are only required with `--send-telegram`.

Model and thinking defaults are managed in `gemini_reporter.py` and should flow
to EC2 through `git pull`. Only add these to `.env` when you intentionally need
a server-local override:

```text
GEMINI_MODEL=gemini-helium
GEMINI_FALLBACK_MODELS=gemini-3.8-flash,gemini-3.5-flash
GEMINI_TEMPERATURE=0.35
GEMINI_MAX_OUTPUT_TOKENS=8192
GEMINI_MAX_RETRIES=2
GEMINI_THINKGLEVEL=low
```

`GEMINI_THINKGLEVEL` applies to `GEMINI_MODEL`; fallback models always use `medium`. Leave `GEMINI_THINKGLEVEL` blank to omit `thinkingConfig`. The
previous `GEMINI_THINKING_LEVEL` name is still accepted for backward
compatibility.
`GEMINI_FALLBACK_MODELS` is a comma-separated fallback list used when the
primary model returns 404 or keeps failing with 429/5xx errors.

Japan and Taiwan reviews also read local-language headlines
(`modules/asia_local_news.py`). Japanese article summaries come from Bing News RSS,
whose terms limit it to personal, non-commercial use. It is on for every run (the owner's
choice, 2026-12-29). To turn it off:

```text
LOCAL_NEWS_BING=0
```

`check_sent.py asia|us` runs from cron after the reviews are due and sends one line when a
message did not go out (`logs/sent.jsonl` holds what was sent or skipped).

Before a run without `--report-date`, `modules/trading_day.py` checks that each market traded
today. A closed market is left out (`[홍콩] 휴장`); when every market of a message is closed,
nothing is sent.

`--region other` sends two messages (China·Hong Kong, Japan·Taiwan). For the stocks that
moved most, `modules/asia_mover_news.py` looks up same-day local headlines, so the review
can say why; stocks without such a headline are reported without a reason. It uses the
same Bing switch for summaries (Hong Kong, Japan, Taiwan).

The Korea, China and US reviews can also use the daily Telegram digest written by
sector_weekly (`modules/telegram_digest.py`). Without a valid file for the trading
day the review is written as before.

```text
DIGEST=off                              # ignore the digest
DIGEST_DIR=/srv/market_digest/outbox    # read-only shared folder, files kept 7 days
DIGEST_GRADES=A,B                       # A only: leave out what no official source confirms
```

```bash
python main.py --region korea --wait-digest 18:22 --save-dir out   # no --send-telegram: compare only
```

## Other readers

With `--send-telegram --send-readers`, the text the owner has just received also goes, one to
one and unchanged, to everyone in `TELEGRAM_READERS` (`readers.py`). A run without
`--send-readers` never reaches them. A bot can only write to someone who pressed Start in it,
so a person on the list gets nothing until then. The owner is told once when a delivery
starts, stops working or works again; alerts never go to the readers.

```bash
python readers.py                                   # who is on the list, who pressed Start
python readers.py --recall 한국 --day 2026-12-28      # delete a review from their chats (48 hours)
```

## Run

```bash
pip install -r requirements.txt
python main.py --region all
python main.py --region korea
python main.py --region us
python main.py --region other
python main.py --region all --send-telegram
python main.py --region korea --report-date 2026-05-21 --send-telegram
```

For cron on a host that runs multiple Telegram bots, run from this repository
directory and keep this repo's `.env` populated. Non-empty values in `.env`
override inherited cron/service environment variables, so the current bot token
is used even if the host has an older `TELEGRAM_BOT_TOKEN` exported.

## EC2 Sync Rule

Treat GitHub as the source of truth for code on EC2. Edit code locally, commit,
push, then let EC2 pull it. On EC2, edit only `.env`, crontab, and logs.

Use this sync helper before manual runs or in cron if the EC2 workspace may have
local tracked edits:

```bash
cd /home/ubuntu/market_review
bash scripts/ec2_sync.sh
```

If tracked files were edited on EC2, the helper saves a patch under
`.local_backups/` and stops before overwriting anything. To explicitly restore
tracked files to the GitHub version and then pull, run:

```bash
bash scripts/ec2_sync.sh --force-restore
```

Backup files and logs are ignored by git.

## Test

```bash
python -m unittest discover -s tests -v
```
