"""Market review runner.

Modules:
  1. Korea
  2. US
  3. Other markets
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

import readers
from check_sent import record
from gemini_reporter import generate_report, lines_not_in_note_style
from modules import etf_flow, korea, other, quote_check, report_guard, telegram_digest, us
from modules.trading_day import closed_countries
from naver_scraper import fetch_global_indicators


def collect_context(
    region: str,
    include_krx: bool,
    include_news: bool,
    report_date: str | None = None,
    digests: dict | None = None,
) -> str:
    digests = digests or {}
    sections = []
    global_indicators = fetch_global_indicators()

    if region in {"all", "korea"}:
        print("[1/3] 한국 데이터 수집")
        sections.append(
            korea.summarize_for_prompt(
                korea.collect(include_krx, include_news, global_indicators, report_date)
            )
            + telegram_digest.korea_block(digests.get("kr"))
        )

    if region in {"all", "us"}:
        print("[2/3] 미국 데이터 수집")
        sections.append(
            us.summarize_for_prompt(us.collect(include_news, global_indicators, report_date))
            + telegram_digest.block(digests.get("us"), "미국")
        )

    if region in {"all", "other"}:
        print("[3/3] 그외 시장 데이터 수집")
        sections.append(
            other.summarize_for_prompt(
                other.collect(include_news, global_indicators, report_date)
            )
            + telegram_digest.block(digests.get("kr"), "중국")
            + telegram_digest.block(digests.get("kr"), "대만")
        )

    return "\n\n".join(sections)


def collect_asia_contexts(
    include_news: bool,
    report_date: str | None = None,
    digests: dict | None = None,
    closed: set[str] = frozenset(),
) -> list[tuple[tuple[str, ...], str]]:
    """One collection, one prompt per message: 중국·홍콩, then 일본·대만. Closed markets are left out."""
    groups = [tuple(c for c in group if c not in closed) for group in other.REPORT_GROUPS]
    if not any(groups):
        return []
    print("[3/3] 그외 시장 데이터 수집")
    data = other.collect(include_news, fetch_global_indicators(), report_date)
    contexts = []
    for countries in filter(None, groups):
        context = other.summarize_for_prompt(data, countries=countries)
        for country in ("중국", "대만"):
            if country in countries:
                context += telegram_digest.block((digests or {}).get("kr"), country)
        contexts.append((countries, context))
    return contexts


def main() -> None:
    parser = argparse.ArgumentParser(description="Compact market review for Telegram")
    parser.add_argument(
        "--region",
        choices=["all", "korea", "us", "other"],
        default="all",
        help="수집/분석 대상",
    )
    parser.add_argument("--no-krx", action="store_true", help="한국 KRX 수급 수집 제외")
    parser.add_argument("--no-news", action="store_true", help="한국 뉴스 수집 제외")
    parser.add_argument("--send-telegram", action="store_true", help="Telegram으로 전송")
    parser.add_argument(
        "--send-readers", action="store_true",
        help="--send-telegram 과 함께: 본인에게 보낸 글을 수신 목록(TELEGRAM_READERS)에도 그대로 전송",
    )
    parser.add_argument("--check-quotes", action="store_true", help="미국: 종목 등락률과 이유의 방향을 시세와 대조")
    parser.add_argument("--print-context", action="store_true", help="Gemini 입력 컨텍스트만 출력")
    parser.add_argument(
        "--report-date",
        help="리포트 제목 기준일. YYYY-MM-DD, YYYYMMDD, YY.MM.DD 형식 지원",
    )
    parser.add_argument("--no-digest", action="store_true", help="텔레그램 일간 요약을 쓰지 않음")
    parser.add_argument("--wait-digest", metavar="HH:MM", help="일간 요약 파일을 이 시각(KST)까지 기다림")
    parser.add_argument("--save-dir", help="입력 컨텍스트와 결과를 이 폴더에 저장 (비교용)")
    parser.add_argument("--structured", action="store_true", help="모델은 이유만 JSON 으로 답하고 숫자와 문장은 코드가 만듦")
    args = parser.parse_args()

    # Live data is always the latest session, so only a run about today can be checked.
    closed = set()
    if not args.report_date and args.region != "all":
        wanted = {"korea": ["한국"], "us": ["미국"], "other": ["한국", *other.COUNTRY_MARKETS]}[args.region]
        closed = closed_countries(wanted)
        if closed >= set(wanted) - ({"한국"} if args.region == "other" else set()):
            print(f"[{args.region}] 휴장이라 시황을 만들지 않음")
            if args.send_telegram:
                for label in {"korea": ["한국"], "us": ["미국"]}.get(args.region) or map("·".join, other.REPORT_GROUPS):
                    record(label, "휴장")
            return
        if args.region == "other" and args.send_telegram:
            for group in other.REPORT_GROUPS:
                if closed >= set(group):
                    record("·".join(group), "휴장")

    people = other_readers() if args.send_telegram and args.send_readers else []

    digests = load_digests(args, closed)
    if args.check_quotes and digests.get("us"):
        try:
            digests["us"] = quote_check.drop_reversed(digests["us"], digests["us"]["trade_date"])
        except Exception as exc:  # noqa: BLE001
            print(f"[대조] 방향 확인 건너뜀: {type(exc).__name__}: {exc}")

    if args.structured:
        failed = structured_reviews(args, digests, closed, people)
        if not failed or not args.send_telegram:
            raise SystemExit(1 if failed else 0)
        # A review that is due goes out the usual way instead; what was sent is not made again.
        print(f"[구조화] {', '.join(failed)}: 지금까지의 방식으로 대신함")
        # That way reads the usual digest: the AI selection keeps all markets in one list, and
        # the Korean review would take the posts about China and Japan for its own.
        os.environ["DIGEST_VARIANT"] = ""
        digests = load_digests(args, closed)
        if args.region == "other":
            closed = closed | {c for group in other.REPORT_GROUPS for c in group if c not in failed}

    if args.region == "other":
        jobs = collect_asia_contexts(not args.no_news, args.report_date, digests, closed)
    else:
        jobs = [(None, collect_context(
            region=args.region,
            include_krx=not args.no_krx,
            include_news=not args.no_news,
            report_date=args.report_date,
            digests=digests,
        ))]

    if args.print_context:
        print("\n\n".join(context for _, context in jobs))
        return

    failed = None
    for countries, context in jobs:
        try:
            publish(args, countries, context, digests, closed, people)
        except Exception as exc:  # one message failing must not hold back the other
            if len(jobs) == 1:
                raise
            print(f"[{'·'.join(countries)}] 실패: {type(exc).__name__}: {exc}")
            failed = exc
    if failed:
        raise SystemExit(1)


def load_digests(args, closed: set[str]) -> dict:
    if args.no_digest:
        return {}
    return {
        market: telegram_digest.load(market, args.report_date, None if country in closed else args.wait_digest)
        for market, country, regions in (("kr", "한국", {"all", "korea", "other"}), ("us", "미국", {"all", "us"}))
        if args.region in regions
    }


def structured_reviews(args, digests: dict, closed: set[str], people: list[tuple[int, str]]) -> list[str]:
    """Reviews built from structured answers (modules/structured.py). Returns the countries of failed messages."""
    from modules import material, structured

    failed: list[str] = []
    try:
        reviews = material.prepare(args.region, args.report_date, digests, closed, not args.no_krx)
    except Exception as exc:  # noqa: BLE001  nothing has been sent yet
        print(f"[구조화] 자료를 모으지 못함: {type(exc).__name__}: {exc}")
        return {"korea": ["한국"], "us": ["미국"]}.get(args.region) or [c for group in other.REPORT_GROUPS for c in group if c not in closed]
    for review in reviews:
        countries = [section["country"] for section in review["sections"]]
        name = f"{review['date'].replace('-', '')}_{'-'.join(countries)}"
        folder = Path(args.save_dir) if args.save_dir else None
        if folder:
            folder.mkdir(parents=True, exist_ok=True)
            (folder / f"{name}_inputs.json").write_text(json.dumps(review, ensure_ascii=False, indent=1), encoding="utf-8")
        if args.print_context:
            print(structured.prompt(review))
            continue
        try:
            text, answer, left_out, measures = structured.write(review)
        except Exception as exc:  # noqa: BLE001  one message failing must not hold back the other
            print(f"[구조화] {name} 실패: {type(exc).__name__}: {exc}")
            failed += countries
            continue
        text += closed_note(tuple(countries) if args.region == "other" else None, closed)
        if folder:
            for part, value in (("answer", answer), ("left_out", left_out), ("measures", measures)):
                (folder / f"{name}_{part}.json").write_text(json.dumps(value, ensure_ascii=False, indent=1), encoding="utf-8")
            (folder / f"{name}_report.txt").write_text(text, encoding="utf-8")
        print("\n" + text + "\n\n[구조화] " + json.dumps(measures, ensure_ascii=False))
        if args.send_telegram:
            send(text, label_of(args.region, countries), people)
    return failed


def other_readers() -> list[tuple[int, str]]:
    """Who else gets this run's reviews. A problem here never stops the owner's own review."""
    try:
        return readers.ready()
    except Exception as exc:  # noqa: BLE001
        print(f"[전달] 수신 목록 확인 실패, 본인에게만 보냄: {type(exc).__name__}: {exc}")
        return []


def closed_note(countries: tuple[str, ...] | None, closed: set[str]) -> str:
    """'[홍콩] 휴장' for the other half of an Asia message."""
    group = next((g for g in other.REPORT_GROUPS if countries and set(countries) <= set(g)), ())
    return "".join(f"\n\n[{c}] 휴장" for c in group if c in closed)


def publish(
    args, countries: tuple[str, ...] | None, context: str, digests: dict, closed: set[str] = frozenset(),
    people: list[tuple[int, str]] = (),
) -> None:
    report = generate_report(context, args.region, args.report_date, countries)
    report = report_guard.check(telegram_digest.drop_copied_lines(report, list(digests.values())), context)
    if args.check_quotes and args.region == "us":
        report = quote_check.check(report, context, telegram_digest.digest_date("us", args.report_date))
    report = etf_flow.insert(report, context)
    report += closed_note(countries, closed)
    if args.save_dir:
        folder = Path(args.save_dir)
        folder.mkdir(parents=True, exist_ok=True)
        day = telegram_digest.digest_date("us" if args.region == "us" else "kr", args.report_date)
        name = f"{day}_{'-'.join(countries) if countries else args.region}"
        (folder / f"{name}_context.txt").write_text(context, encoding="utf-8")
        (folder / f"{name}_report.txt").write_text(report, encoding="utf-8")
    loose = lines_not_in_note_style(report)
    if loose:
        print(f"[문체] 개조식이 아닌 문장 {len(loose)}개: {loose[0][-40:]}")
    print("\n" + report)

    if args.send_telegram:
        send(report, label_of(args.region, countries), people)


def label_of(region: str, countries) -> str:
    group = next((g for g in other.REPORT_GROUPS if countries and set(countries) <= set(g)), None)
    return "·".join(group) if group else {"korea": "한국", "us": "미국"}.get(region, region)


def send(report: str, label: str, people: list[tuple[int, str]]) -> None:
    from telegram_sender import send_telegram

    send_telegram(report)
    print("\n[telegram] sent")
    record(label, "발송")
    if people:
        try:
            readers.deliver(report, label, people)
        except Exception as exc:  # noqa: BLE001  the owner has the review; this must not undo that
            print(f"[전달] 중단: {type(exc).__name__}: {exc}")


if __name__ == "__main__":
    main()
