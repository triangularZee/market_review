"""Tell the reader when a review that was due today did not go out.

main.py records every message it sends, or skips because the markets were closed.
Cron runs this after the reviews are due:  python check_sent.py asia | us  [--dry-run]
"""

from __future__ import annotations

import argparse
import json
import re
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

KST = ZoneInfo("Asia/Seoul")
FOLDER = Path(__file__).resolve().parent / "logs"
DUE = {"asia": ["한국", "중국·홍콩", "일본·대만"], "us": ["미국"]}
TOKEN = re.compile(r"\d{6,}:[A-Za-z0-9_-]{20,}")
KEEP_LINES = 400


def _now() -> datetime:
    return datetime.now(KST)


def record(label: str, result: str) -> None:
    """Append one line; a full disk or a bad folder must never stop a review."""
    try:
        FOLDER.mkdir(exist_ok=True)
        path = FOLDER / "sent.jsonl"
        lines = path.read_text(encoding="utf-8").splitlines()[-KEEP_LINES:] if path.exists() else []
        now = _now()
        lines.append(json.dumps(
            {"day": now.strftime("%Y-%m-%d"), "at": now.strftime("%H:%M:%S"), "label": label, "result": result},
            ensure_ascii=False,
        ))
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError as exc:
        print(f"[기록] 실패: {type(exc).__name__}")


def missing(which: str) -> list[str]:
    done = set()
    try:
        for line in (FOLDER / "sent.jsonl").read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if row.get("day") == _now().strftime("%Y-%m-%d"):
                done.add(row.get("label"))
    except OSError:
        pass  # no record at all means nothing was sent
    return [label for label in DUE[which] if label not in done]


def last_error() -> str:
    """The last failure in the end of the log, without anything that looks like a token."""
    try:
        tail = (FOLDER / "market.log").read_text(encoding="utf-8", errors="replace").splitlines()[-60:]
    except OSError:
        return ""
    found = [line.strip() for line in tail if re.search(r"^\w*(?:Error|Exception)\b|\] 실패: |^requests\.", line.strip())]
    return TOKEN.sub("***", found[-1])[:200] if found else ""


def main() -> None:
    parser = argparse.ArgumentParser(description="Alert when a due review was not sent")
    parser.add_argument("which", choices=DUE)
    parser.add_argument("--dry-run", action="store_true", help="보내지 않고 출력만")
    args = parser.parse_args()
    labels = missing(args.which)
    print(f"[발송 확인] {_now():%m/%d %H:%M} {args.which}: " + (f"안 나감 {', '.join(labels)}" if labels else "모두 정상"))
    if not labels:
        return
    text = f"[시황 알림] {_now():%m/%d %H:%M} 현재 안 나간 시황: {', '.join(labels)}"
    error = last_error()
    text += f"\n마지막 오류: {error}" if error else "\n기록에 남은 오류 없음 (아직 실행 중이거나 시작되지 않음)"
    if args.dry_run:
        print(text)
        return
    from telegram_sender import send_telegram

    send_telegram(text)


if __name__ == "__main__":
    main()
