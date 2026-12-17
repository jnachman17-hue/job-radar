"""Keyword pre-filter and Claude relevance scoring."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
FILTERS = yaml.safe_load((ROOT / "config/filters.yaml").read_text())
# The PROFILE secret, if set, overrides the file so the profile can stay
# private even when the repo is public.
PROFILE = os.environ.get("PROFILE") or (ROOT / "config/profile.md").read_text()


def _rx(words):
    return re.compile(r"\b(" + "|".join(re.escape(str(w)) for w in words) + r")\b", re.I)


LOC_RX = _rx(FILTERS["locations"])
EXCL_RX = _rx(FILTERS["title_exclude"])
INCL_RX = _rx(FILTERS["title_include"])
US_REMOTE_RX = re.compile(r"\b(united states|usa|u\.s\.|us)\b.*remote|remote.*\b(united states|usa|u\.s\.|us)\b", re.I)


def location_ok(loc: str) -> bool:
    loc = loc or ""
    if not loc.strip():
        return True  # unknown location: let Claude judge from the description
    if LOC_RX.search(loc) or US_REMOTE_RX.search(loc):
        return True
    return loc.strip().lower().strip("()- ") in ("remote", "remote remote", "anywhere", "remote, remote")


def prefilter(job: dict) -> bool:
    t = job["title"] or ""
    return bool(INCL_RX.search(t)) and not EXCL_RX.search(t) and location_ok(job["location"])


SCHEMA = {
    "type": "object",
    "properties": {
        "results": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "score": {"type": "integer"},
                    "reason": {"type": "string"},
                    "summary": {"type": "array", "items": {"type": "string"}},
                    "pay": {"type": "string"},
                    "apply_by": {"type": "string"},
                    "eligibility": {"type": "string"},
                    "work_mode": {"type": "string"},
                },
                "required": ["id", "score", "reason", "summary", "pay", "apply_by",
                             "eligibility", "work_mode"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["results"],
    "additionalProperties": False,
}

SYSTEM = f"""You screen new job postings for one job seeker and decide which ones
are worth an instant phone alert. Their profile:

{PROFILE}

For each posting, give a score from 0 to 10:
- 9-10: squarely the kind of role they want, entry level, in a wanted city.
- 7-8: a strong, realistic fit they would want to apply to today.
- 5-6: plausible but a stretch or off-center; fine for a daily digest.
- 0-4: not a fit (wrong function, too senior, wrong place, internship, IB).
The reason is one short sentence (under 20 words) on why you gave that score
(internal, not shown to them).

Also extract, only from the posting text (never guess; write "not listed" when
the posting doesn't say):
- summary: 3 bullets, each under 18 words, on what the job actually does day
  to day and the key requirements. Plain and concrete, no hype.
- pay: salary or hourly range as written, e.g. "$85k-$100k + bonus".
- apply_by: application deadline or start date if stated.
- eligibility: who it is for, e.g. "Spring 2027 grads", "0-2 yrs exp",
  "2026 grads", "CFA L1 preferred", "US work auth required".
- work_mode: "on-site", "hybrid (3 days)", "remote", or "not listed".
Return exactly one result per posting id given."""


# USD per million tokens (input, output), Anthropic list prices Dec 2026.
PRICES = {
    "claude-opus-5-5": (4.0, 20.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.10, 0.50),
}
SPEND = {"usd": 0.0, "calls": 0}


def _track(model: str, usage) -> None:
    inp, out = PRICES.get(model, (4.0, 20.0))
    SPEND["usd"] += (usage.input_tokens * inp + usage.output_tokens * out) / 1e6
    SPEND["calls"] += 1


def score(jobs: list[dict]) -> dict[str, dict]:
    """Returns {job_id: {score, reason}}. Batches 20 postings per call."""
    if not jobs:
        return {}
    import anthropic

    client = anthropic.Anthropic()
    model = os.environ.get("CLAUDE_MODEL") or "claude-opus-5-5"
    out: dict[str, dict] = {}
    for i in range(0, len(jobs), 20):
        batch = jobs[i:i + 20]
        listing = "\n\n".join(
            f"id: {j['id']}\ncompany: {j['company']}\ntitle: {j['title']}\n"
            f"location: {j['location']}\nposted: {j['posted']}\n"
            f"description: {j['description'][:3500] or '(none)'}"
            for j in batch)
        try:
            resp = client.beta.messages.create(
                model=model,
                max_tokens=8000,
                system=SYSTEM,
                messages=[{"role": "user", "content": f"Score these postings:\n\n{listing}"}],
                output_config={"effort": "low",
                               "format": {"type": "json_schema", "schema": SCHEMA}},
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
        except anthropic.APIStatusError as e:
            print(f"claude scoring failed ({e.status_code}): {e.message}")
            continue
        except anthropic.APIConnectionError as e:
            print(f"claude scoring connection error: {e}")
            continue
        _track(model, resp.usage)
        if resp.stop_reason == "refusal":
            print("claude declined a scoring batch; skipping it")
            continue
        text = next((b.text for b in resp.content if b.type == "text"), "")
        try:
            for r in json.loads(text)["results"]:
                out[r["id"]] = {**r, "score": int(r["score"])}
        except (ValueError, KeyError) as e:
            print(f"could not parse scoring output: {e}")
    return out
