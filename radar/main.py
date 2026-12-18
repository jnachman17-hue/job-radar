"""One scan: fetch every known job board, find postings not seen before,
filter, score with Claude, alert on Telegram.

Run: python -m radar.main
"""
from __future__ import annotations

import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from . import notify, score, sources
from .state import load, save

ROOT = Path(__file__).resolve().parent.parent
ALERT_MIN = int(os.environ.get("ALERT_MIN_SCORE", "7"))
DIGEST_MIN = int(os.environ.get("DIGEST_MIN_SCORE", "5"))
DIGEST_HOUR_NY = int(os.environ.get("DIGEST_HOUR_NY", "9"))
ADZUNA_EVERY_HOURS = int(os.environ.get("ADZUNA_EVERY_HOURS", "3"))
MAX_AGE_DAYS = 7          # ignore "new to us" postings that are older than this
MAX_SCORED_PER_RUN = 200  # cost guard


def board_key(b: dict) -> str:
    return f"{b['ats']}:{b.get('slug') or b.get('tenant')}"


def fetch_board(b: dict) -> tuple[dict, list[dict] | None]:
    try:
        if b["ats"] == "workday":
            jobs = sources.workday(b["host"], b["tenant"], b["site"], b["name"])
        else:
            jobs = sources.FETCHERS[b["ats"]](b["slug"], b["name"])
        return b, jobs
    except Exception as e:  # noqa: BLE001
        if "429" in str(e):
            b["_rate_limited"] = True  # not the board's fault; don't count it
        else:
            print(f"fetch failed {board_key(b)}: {str(e)[:150]}")
        return b, None


def norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


REPORT_HOUR_NY = int(os.environ.get("REPORT_HOUR_NY", "22"))


def usage_report(usage: dict, today: str) -> str:
    """Spend is computed from the token counts Claude returns on each call, at
    list prices. The real balance lives in the Anthropic Console; set the repo
    variables CREDIT_BALANCE_USD and CREDIT_BALANCE_DATE to anchor the estimate."""
    t = usage.get(today, {})
    week = sorted(usage)[-7:]
    avg = sum(usage[d]["usd"] for d in week) / max(len(week), 1)
    month = sum(v["usd"] for d, v in usage.items() if d[:7] == today[:7])
    az_month = sum(v["adzuna_calls"] for d, v in usage.items() if d[:7] == today[:7])
    lines = ["📊 <b>Daily usage</b>",
             f"Claude today: ${t.get('usd', 0):.2f} ({t.get('claude_calls', 0)} calls, {t.get('runs', 0)} scans)",
             f"Claude this month: ${month:.2f} · 7-day avg ${avg:.2f}/day"]
    bal, since = os.environ.get("CREDIT_BALANCE_USD"), os.environ.get("CREDIT_BALANCE_DATE")
    if bal and since:
        spent = sum(v["usd"] for d, v in usage.items() if d >= since)
        left = float(bal) - spent
        runway = f"~{left / avg:.0f} days at this rate" if avg > 0 else "no spend yet"
        lines.append(f"Est. credits left: ${left:.2f} ({runway})")
    else:
        lines.append("Set CREDIT_BALANCE_USD + CREDIT_BALANCE_DATE repo variables to see credits left.")
    lines.append(f"Adzuna this month: {az_month}/5,000 calls (today {t.get('adzuna_calls', 0)}/500)")
    return "\n".join(lines)


def run_test(results) -> None:
    """Manual test: proves Telegram and Claude both work by scoring a sample
    of postings that are already live and sending the best three."""
    all_jobs = [j for _, jobs in results if jobs for j in jobs]
    cand = [sources.enrich(j) for j in sorted((j for j in all_jobs if score.prefilter(j)),
                                              key=lambda j: j["posted"], reverse=True)[:40]]
    model = os.environ.get("CLAUDE_MODEL") or "claude-opus-5-5"
    notify.send(f"✅ Job Radar is connected. {len(all_jobs)} live postings on {len(results)} boards; "
                f"{len(cand)} recent ones pass the keyword filter. Scoring a sample with {model}...")
    s = score.score(cand) if os.environ.get("ANTHROPIC_API_KEY") else {}
    if not s:
        notify.send("⚠️ Claude scoring returned nothing (check ANTHROPIC_API_KEY / credits). Alerts would be unscored.")
        return
    top = sorted(cand, key=lambda j: -s.get(j["id"], {"score": -1})["score"])[:3]
    notify.send("🧪 <b>Test</b>: top 3 already-open postings right now (not new; real alerts only fire for new ones)\n\n"
                + "\n\n".join(notify.fmt(j, s.get(j["id"])) for j in top))


def main() -> None:
    now = datetime.now(timezone.utc)
    boards = load("boards.json", [])
    seen: dict[str, str] = load("seen.json", {})
    seen_keys: dict[str, str] = load("seen_titles.json", {})
    baselined: list[str] = load("baselined.json", [])
    digest: list[dict] = load("digest.json", [])
    meta = load("meta.json", {})
    candidates: list[str] = load("candidates.json", [])

    # Workday, SmartRecruiters and Greenhouse rate-limit per client, so read
    # those boards in smaller separate pools (Greenhouse 429'd ~80% of boards
    # at 48 threads once the list grew to ~2,800 boards).
    wd = [b for b in boards if b["ats"] == "workday"]
    sr = [b for b in boards if b["ats"] == "smartrecruiters"]
    gh = [b for b in boards if b["ats"] == "greenhouse"]
    other = [b for b in boards if b["ats"] not in ("workday", "smartrecruiters", "greenhouse")]
    with ThreadPoolExecutor(32) as ex, ThreadPoolExecutor(2) as ex_wd, \
            ThreadPoolExecutor(6) as ex_sr, ThreadPoolExecutor(10) as ex_gh:
        f_wd = ex_wd.map(fetch_board, wd)
        f_sr = ex_sr.map(fetch_board, sr)
        f_gh = ex_gh.map(fetch_board, gh)
        results = list(ex.map(fetch_board, other)) + list(f_gh) + list(f_sr) + list(f_wd)
    failed = sum(1 for _, j in results if j is None)
    print(f"fetch failures: {failed} of {len(results)} boards")

    if os.environ.get("RADAR_TEST"):
        run_test(results)

    fresh: list[dict] = []
    total = 0
    for b, jobs in results:
        if jobs is None:
            if not b.pop("_rate_limited", False):
                b["fails"] = b.get("fails", 0) + 1
            continue
        b["fails"] = 0
        total += len(jobs)
        key = board_key(b)
        first_time = key not in baselined
        for j in jobs:
            if j["id"] in seen:
                continue
            seen[j["id"]] = now.date().isoformat()
            if not first_time:
                fresh.append(j)
        if first_time:
            baselined.append(key)  # first fetch of a board: record, don't alert

    # Broad discovery feed, every few hours.
    last_az = meta.get("last_adzuna", "")
    if not last_az or now - datetime.fromisoformat(last_az) >= timedelta(hours=ADZUNA_EVERY_HOURS):
        az = sources.adzuna()
        if az:
            meta["last_adzuna"] = now.isoformat()
            first_az = "adzuna" not in baselined
            known = {norm(c) for c in candidates} | {norm(b["name"]) for b in boards}
            for j in az:
                if j["company"] and norm(j["company"]) not in known:
                    candidates.append(j["company"])
                    known.add(norm(j["company"]))
                if j["id"] in seen:
                    continue
                seen[j["id"]] = now.date().isoformat()
                if not first_az:
                    fresh.append(j)
            if first_az:
                baselined.append("adzuna")
            total += len(az)

    # Drop stale reposts and cross-source duplicates.
    cutoff = (date.today() - timedelta(days=MAX_AGE_DAYS)).isoformat()
    new_jobs = []
    for j in fresh:
        if j["posted"] and j["posted"] < cutoff:
            continue
        k = f"{norm(j['company'])}|{norm(j['title'])}|{norm(j['location'])[:20]}"
        if k in seen_keys:
            continue
        seen_keys[k] = now.date().isoformat()
        new_jobs.append(j)

    passing = [sources.enrich(j) for j in new_jobs if score.prefilter(j)][:MAX_SCORED_PER_RUN]
    print(f"boards={len(boards)} postings={total} new={len(new_jobs)} prefilter_pass={len(passing)} model={os.environ.get('CLAUDE_MODEL') or 'claude-opus-5-5 (default)'}")

    scores = score.score(passing) if os.environ.get("ANTHROPIC_API_KEY") else {}
    for j in passing:
        s = scores.get(j["id"])
        if s is None and not os.environ.get("ANTHROPIC_API_KEY"):
            notify.send("🆕 " + notify.fmt(j, None))  # no Claude key: alert on keyword match
        elif s and s["score"] >= ALERT_MIN:
            notify.send("🔥 " + notify.fmt(j, s))
        elif s and s["score"] >= DIGEST_MIN:
            digest.append({**j, "description": "", "s": s})

    # Daily digest of the "maybe" tier.
    from zoneinfo import ZoneInfo
    ny = now.astimezone(ZoneInfo("America/New_York"))
    today = ny.date().isoformat()
    if ny.hour == DIGEST_HOUR_NY and meta.get("last_digest") != today:
        meta["last_digest"] = today
        if digest:
            digest.sort(key=lambda d: -d["s"]["score"])
            msg = "📋 <b>Daily digest</b>: possible fits from the last 24h\n\n" + \
                  "\n\n".join(notify.fmt(d, d["s"]) for d in digest[:25])
            notify.send(msg)
        digest = []

    # Usage log and end-of-day usage report (10 PM New York).
    usage = meta.setdefault("usage", {})
    u = usage.setdefault(today, {"usd": 0.0, "claude_calls": 0, "adzuna_calls": 0, "runs": 0})
    u["usd"] = round(u["usd"] + score.SPEND["usd"], 4)
    u["claude_calls"] += score.SPEND["calls"]
    u["adzuna_calls"] += sources.ADZUNA_CALLS[0]
    u["runs"] += 1
    for d in [d for d in usage if d < (date.today() - timedelta(days=60)).isoformat()]:
        del usage[d]
    if ny.hour == REPORT_HOUR_NY and meta.get("last_report") != today:
        meta["last_report"] = today
        notify.send(usage_report(usage, today))

    # Keep state small: forget ids after 120 days.
    old = (date.today() - timedelta(days=120)).isoformat()
    seen = {k: v for k, v in seen.items() if v >= old}
    seen_keys = {k: v for k, v in seen_keys.items() if v >= old}

    save("boards.json", boards)
    save("seen.json", seen)
    save("seen_titles.json", seen_keys)
    save("baselined.json", baselined)
    save("digest.json", digest)
    save("meta.json", meta)
    save("candidates.json", candidates)


if __name__ == "__main__":
    main()
