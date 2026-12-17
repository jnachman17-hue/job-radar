"""Telegram notifications."""
from __future__ import annotations

import html
import os

import requests


def send(text: str) -> None:
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not (token and chat):
        print("[no telegram secrets set] would send:\n" + text)
        return
    r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage", json={
        "chat_id": chat, "text": text[:4000], "parse_mode": "HTML",
        "disable_web_page_preview": True}, timeout=20)
    if not r.ok:
        print(f"telegram error {r.status_code}: {r.text[:200]}")


def fmt(job: dict, s: dict | None) -> str:
    e = html.escape
    s = s or {}
    lines = [f"<b>{e(job['title'])}</b> · {e(job['company'])}"]
    where = job["location"] or "location not listed"
    meta = f"📍 {e(where)}"
    if s.get("work_mode") and s["work_mode"] != "not listed":
        meta += f" ({e(s['work_mode'])})"
    meta += f" · 🗓 posted {e(job['posted'] or 'date n/a')}"
    lines.append(meta)
    for b in (s.get("summary") or [])[:4]:
        lines.append(f"• {e(b)}")
    facts = []
    for icon, key in (("💰", "pay"), ("⏳", "apply_by"), ("🎓", "eligibility")):
        v = s.get(key)
        if v and v.lower() != "not listed":
            facts.append(f"{icon} {e(v)}")
    if facts:
        lines.append(" · ".join(facts))
    lines.append(f'<a href="{e(job["url"], quote=True)}">Apply</a> · via {e(job.get("source", ""))}')
    return "\n".join(lines)
