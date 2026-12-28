"""Other people who receive the same review as the owner, one to one, from the same bot.

TELEGRAM_READERS in .env lists them as id:name,id:name. main.py --send-readers sends each of
them the text the owner has just received. Without that flag a run reaches the owner only, so
a test by hand never lands in somebody else's chat.

A bot can only write to someone who pressed Start in it: a person on the list gets nothing
until then. Alerts (check_sent.py and the notes below) go to the owner only.

  python readers.py                                    who is on the list, and who pressed Start
  python readers.py --recall 한국 [--day 2026-12-28]     delete a review from their chats (48 hours)
"""

from __future__ import annotations

import argparse
import json
import os
import re
import time
from datetime import datetime

import requests
from urllib3.exceptions import ConnectTimeoutError, NewConnectionError

import check_sent
import telegram_sender

RECALL_HOURS = 48
SENT, UNSURE, RECALLED = "발송", "확인 필요", "회수"


class TelegramError(RuntimeError):
    """unsure: no answer came back, so the message may or may not have arrived."""

    def __init__(self, reason: str, unsure: bool = False):
        super().__init__(reason)
        self.unsure = unsure


def _never_left(exc: requests.RequestException) -> bool:
    reason = getattr(exc.args[0], "reason", None) if exc.args else None
    return isinstance(reason, (NewConnectionError, ConnectTimeoutError))


def call(method: str, **payload):
    """One Bot API call. The address holds the bot token, so an error carries only the reason."""
    url = f"https://api.telegram.org/bot{os.environ.get('TELEGRAM_BOT_TOKEN', '')}/{method}"
    error = None
    for attempt in range(3):
        try:
            response = requests.post(url, json=payload, timeout=30)
        except requests.RequestException as exc:
            # Repeating is only safe when the request never left: nobody should get a review twice.
            error = TelegramError(type(exc).__name__, unsure=not _never_left(exc))
            if error.unsure:
                break
            time.sleep(2 * (attempt + 1))
            continue
        try:
            body = response.json()
        except ValueError:
            body = {}
        if body.get("ok"):
            return body["result"]
        code = body.get("error_code") or response.status_code
        error = TelegramError(str(body.get("description") or f"HTTP {code}"))
        if code == 429:
            time.sleep(min(60, int((body.get("parameters") or {}).get("retry_after", 5))) + 1)
        elif code >= 500:
            time.sleep(2 * (attempt + 1))
        else:
            break
    raise error from None


def _reason(exc: Exception) -> str:
    text = str(exc).lower()
    if "blocked" in text:
        return "봇을 차단함"
    if "not found" in text or "initiate conversation" in text:
        return "봇에서 '시작'을 누르지 않음"
    if "deactivated" in text:
        return "탈퇴한 계정"
    return str(exc)[:80]


def listed() -> list[tuple[int, str]]:
    """[(id, name)] without the owner. One unreadable entry stops the whole list: better nobody
    than somebody left out without a word."""
    people = {}
    for entry in filter(None, (part.strip() for part in os.environ.get("TELEGRAM_READERS", "").split(","))):
        match = re.fullmatch(r"(\d{5,15})\s*:\s*(\S.*)", entry)
        if not match:
            raise ValueError("TELEGRAM_READERS 형식이 잘못됨 (숫자ID:이름,숫자ID:이름)")
        people[int(match[1])] = match[2]
    people.pop(int(os.environ.get("TELEGRAM_CHAT_ID") or 0), None)
    return list(people.items())


def started(chat_id: int) -> bool:
    """False only when Telegram says the bot does not know this person."""
    try:
        call("getChat", chat_id=chat_id)
    except TelegramError as exc:
        return "not found" not in str(exc).lower()
    return True


def ready() -> list[tuple[int, str]]:
    """The people on the list who can be written to."""
    everyone = listed()
    known = {chat_id for chat_id, _ in everyone if started(chat_id)}
    if len(known) < len(everyone):
        time.sleep(3)  # a bot that has been idle may need its first call to notice a new Start
        known |= {chat_id for chat_id, _ in everyone if chat_id not in known and started(chat_id)}
    for chat_id, name in everyone:
        if chat_id not in known:
            print(f"[전달] {name}: 아직 봇에서 '시작'을 누르지 않아 보내지 않음")
    return [person for person in everyone if person[0] in known]


def _rows() -> list[dict]:
    try:
        lines = (check_sent.FOLDER / "readers.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    rows = []
    for line in lines:
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows


def _save(rows: list[dict]) -> None:
    try:
        check_sent.FOLDER.mkdir(exist_ok=True)
        text = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows[-check_sent.KEEP_LINES:])
        (check_sent.FOLDER / "readers.jsonl").write_text(text, encoding="utf-8")
    except OSError as exc:
        print(f"[전달] 기록 실패: {type(exc).__name__}")


def deliver(text: str, label: str, people: list[tuple[int, str]]) -> None:
    """Send the text to each person. What goes wrong with one never keeps it from the others.

    The owner hears about a change (first delivery, not arriving, arriving again), not about
    the same failure after every review.
    """
    rows, notes = _rows(), []
    for chat_id, name in people:
        before = next((row["result"] for row in reversed(rows) if row["reader"] == chat_id), None)
        ids, result = [], SENT
        try:
            for number, chunk in enumerate(telegram_sender.split_telegram(text)):
                if number:
                    time.sleep(1.1)  # one message a second in the same chat
                sent = call("sendMessage", chat_id=chat_id, text=chunk, disable_web_page_preview=True)
                ids.append(sent["message_id"])
        except Exception as exc:  # noqa: BLE001
            result = UNSURE if ids or getattr(exc, "unsure", True) else f"실패: {_reason(exc)}"
        rows.append({
            "at": check_sent._now().isoformat(timespec="seconds"), "reader": chat_id, "name": name,
            "label": label, "result": result, "ids": ids,
        })
        _save(rows)
        print(f"[전달] {name}: {result}")
        if result == UNSURE:
            notes.append(f"{name}: {label} 시황을 받았는지 확인 필요")
        elif result != SENT and result != before:
            notes.append(f"{name}: {label} 시황이 가지 않음 ({result.removeprefix('실패: ')})")
        elif result == SENT and before is None:
            notes.append(f"{name}: 시황 발송 시작")
        elif result == SENT and before.startswith("실패"):
            notes.append(f"{name}: 다시 정상 발송")
    if notes:
        telegram_sender.send_telegram("[시황 전달]\n" + "\n".join(notes))


def recall(label: str, day: str | None = None) -> None:
    """Delete one review from every reader's chat; the owner's copy stays."""
    now, rows = check_sent._now(), _rows()
    day = day or now.strftime("%Y-%m-%d")
    found = [r for r in rows if r["label"] == label and r["at"].startswith(day) and r["ids"] and r["result"] != RECALLED]
    if not found:
        print(f"[회수] {day} {label}: 지울 글이 없음")
    for row in found:
        problem = ""
        if (now - datetime.fromisoformat(row["at"])).total_seconds() > RECALL_HOURS * 3600:
            problem = f"{RECALL_HOURS}시간이 지나 지울 수 없음"
        else:
            for message_id in row["ids"]:
                try:
                    call("deleteMessage", chat_id=row["reader"], message_id=message_id)
                except TelegramError as exc:
                    if "not found" not in str(exc).lower():  # already deleted by the reader is fine
                        problem = str(exc)[:80]
        if not problem:
            row["result"] = RECALLED
        print(f"[회수] {row['name']}: {problem or '지움'}")
    _save(rows)


def main() -> None:
    parser = argparse.ArgumentParser(description="본인과 같은 시황을 받는 사람 확인 · 회수")
    parser.add_argument("--recall", metavar="시황", choices=["한국", "중국·홍콩", "일본·대만", "미국"], help="받은 사람 대화방에서 지울 시황")
    parser.add_argument("--day", help="보낸 날 (KST, YYYY-MM-DD). 기본은 오늘")
    args = parser.parse_args()
    if args.recall:
        recall(args.recall, args.day)
        return
    people, rows = listed(), _rows()
    print(f"수신 목록 {len(people)}명")
    for chat_id, name in people:
        last = next((f"{r['at'][5:16]} {r['label']} {r['result']}" for r in reversed(rows) if r["reader"] == chat_id), "없음")
        print(f"- {name}: {'시작함' if started(chat_id) else '아직 시작을 누르지 않음'} · 마지막 발송 {last}")


if __name__ == "__main__":
    main()
