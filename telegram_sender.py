"""Telegram message delivery."""

from __future__ import annotations

import os
import re
import time

import requests

from env_loader import load_repo_env


load_repo_env()


def split_telegram(text: str, limit: int = 3900) -> list[str]:
    """Messages of at most limit characters. One that must be cut is cut where a country begins ("[대만]"),
    so that a few last lines do not arrive on their own."""
    chunks = []
    current = []
    current_len = 0
    for line in text.splitlines():
        if len(line) + 1 > limit:
            if current:
                chunks.append("\n".join(current).strip())
                current = []
                current_len = 0
            for start in range(0, len(line), limit):
                chunks.append(line[start : start + limit].strip())
            continue
        add_len = len(line) + 1
        if current and current_len + add_len > limit:
            size = lambda part: sum(len(kept) + 1 for kept in part)
            at = next((
                i for i in range(len(current) - 1, 0, -1) if re.fullmatch(r"\[[가-힣]+\]", current[i])
                and size(current[:i]) >= limit // 4 and size(current[i:]) + add_len <= limit
            ), len(current))
            chunks.append("\n".join(current[:at]).strip())
            current = [*current[at:], line]
            current_len = size(current)
        else:
            current.append(line)
            current_len += add_len
    if current:
        chunks.append("\n".join(current).strip())
    return chunks


def send_telegram(text: str, retries: int = 2) -> None:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "")
    if not token or not chat_id:
        raise ValueError("TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID 환경변수가 필요합니다.")

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    for chunk in split_telegram(text):
        last_error = None
        for attempt in range(retries + 1):
            try:
                resp = requests.post(
                    url,
                    json={
                        "chat_id": chat_id,
                        "text": chunk,
                        "disable_web_page_preview": True,
                    },
                    timeout=30,
                )
                resp.raise_for_status()
                last_error = None
                break
            except requests.RequestException as exc:
                last_error = exc
                if attempt < retries:
                    time.sleep(1.5 * (attempt + 1))
        if last_error is not None:
            # The request URL holds the bot token, so keep it out of the message and the log.
            status = getattr(last_error.response, "status_code", None)
            raise RuntimeError(f"Telegram 전송 실패: {type(last_error).__name__} {status or ''}".strip()) from None
