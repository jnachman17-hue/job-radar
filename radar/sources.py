"""Fetchers for public job feeds. Each returns a list of Job dicts:

    {id, company, title, location, url, posted (ISO date or ""), source,
     description (short plain text, may be "")}

No logins are used anywhere. Every endpoint here is the public JSON feed that
the employer's own careers page reads.
"""
from __future__ import annotations

import html
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor

import requests

UA = {"User-Agent": "job-radar/1.0 (personal job alert script)"}
TIMEOUT = 20
_TAG = re.compile(r"<[^>]+>")


def _text(s: str | None, limit: int = 4000) -> str:
    if not s:
        return ""
    s = _TAG.sub(" ", html.unescape(s))
    return re.sub(r"\s+", " ", s).strip()[:limit]


def _get(url, tries=4, **kw):
    """GET JSON. On 429 (rate limit) wait and retry instead of failing."""
    for i in range(tries):
        r = requests.get(url, headers=UA, timeout=TIMEOUT, **kw)
        if r.status_code != 429 or i == tries - 1:
            break
        try:
            wait = float(r.headers.get("Retry-After", ""))
        except ValueError:
            wait = 2 ** (i + 1)
        time.sleep(min(wait, 20))
    r.raise_for_status()
    return r.json()


# ---------------------------------------------------------------- Greenhouse
def greenhouse(slug: str, name: str) -> list[dict]:
    # Without content: much lighter. Descriptions are fetched later, only for
    # postings that pass the keyword filter (see enrich).
    data = _get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs")
    return [{
        "id": f"gh:{slug}:{j['id']}",
        "company": name,
        "title": j.get("title", ""),
        "location": (j.get("location") or {}).get("name") or "",
        "url": j.get("absolute_url", ""),
        "posted": (j.get("first_published") or j.get("updated_at") or "")[:10],
        "source": "greenhouse",
        "description": _text(j.get("content")),
    } for j in data.get("jobs", [])]


# --------------------------------------------------------------------- Lever
def lever(slug: str, name: str) -> list[dict]:
    data = _get(f"https://api.lever.co/v0/postings/{slug}", params={"mode": "json"})
    out = []
    for j in data:
        cats = j.get("categories") or {}
        created = j.get("createdAt")
        out.append({
            "id": f"lv:{slug}:{j['id']}",
            "company": name,
            "title": j.get("text", ""),
            "location": cats.get("location") or ", ".join(cats.get("allLocations") or []) or "",
            "url": j.get("hostedUrl", ""),
            "posted": _epoch_ms(created),
            "source": "lever",
            "description": _text(j.get("descriptionPlain") or j.get("description")),
        })
    return out


def _epoch_ms(v) -> str:
    if not v:
        return ""
    from datetime import datetime, timezone
    return datetime.fromtimestamp(v / 1000, tz=timezone.utc).date().isoformat()


# --------------------------------------------------------------------- Ashby
def ashby(slug: str, name: str) -> list[dict]:
    data = _get(f"https://api.ashbyhq.com/posting-api/job-board/{slug}")
    out = []
    for j in data.get("jobs", []):
        locs = [j.get("location") or ""] + [
            (s or {}).get("location", "") for s in (j.get("secondaryLocations") or [])]
        out.append({
            "id": f"ab:{slug}:{j['id']}",
            "company": name,
            "title": j.get("title", ""),
            "location": "; ".join(l for l in locs if l) + (" (remote)" if j.get("isRemote") else ""),
            "url": j.get("jobUrl", ""),
            "posted": (j.get("publishedAt") or "")[:10],
            "source": "ashby",
            "description": _text(j.get("descriptionPlain") or j.get("descriptionHtml")),
        })
    return out


# ----------------------------------------------------------- SmartRecruiters
def smartrecruiters(slug: str, name: str) -> list[dict]:
    out, offset = [], 0
    while True:
        data = _get(f"https://api.smartrecruiters.com/v1/companies/{slug}/postings",
                    params={"limit": 100, "offset": offset})
        for j in data.get("content", []):
            loc = j.get("location") or {}
            out.append({
                "id": f"sr:{slug}:{j['id']}",
                "company": name,
                "title": j.get("name", ""),
                "location": ", ".join(x for x in [loc.get("city"), loc.get("region")] if x)
                            + (" (remote)" if loc.get("remote") else ""),
                "url": f"https://jobs.smartrecruiters.com/{slug}/{j['id']}",
                "posted": (j.get("releasedDate") or "")[:10],
                "source": "smartrecruiters",
                "description": "",
            })
        offset += 100
        if offset >= data.get("totalFound", 0) or offset >= 1000:
            return out


# ------------------------------------------------------------------- Workday
def _post_retry(url, body, tries=4):
    import time
    for i in range(tries):
        r = requests.post(url, headers={**UA, "Content-Type": "application/json",
                                        "Accept": "application/json", "Accept-Language": "en-US"},
                          json=body, timeout=TIMEOUT)
        if r.status_code == 429:
            print(f"workday 429 {url} retry-after={r.headers.get('Retry-After')} body={r.text[:120]!r}")
        if r.status_code != 429:
            r.raise_for_status()
            return r.json()
        time.sleep(3 * (i + 1))
    r.raise_for_status()


def workday(host: str, tenant: str, site: str, name: str) -> list[dict]:
    """host like 'nb.wd1.myworkdayjobs.com'. Workday caps a page at 20 and
    rate-limits hard, so read only the first 60 postings (Workday lists the
    newest first by default) and back off on 429."""
    import time
    base = f"https://{host}/wday/cxs/{tenant}/{site}"
    seen, out = set(), []
    for offset in (0, 20, 40):
        posts = _post_retry(f"{base}/jobs", {"limit": 20, "offset": offset, "searchText": "",
                                             "appliedFacets": {}}).get("jobPostings", [])
        for j in posts:
            path = j.get("externalPath", "")
            if not path or path in seen:
                continue
            seen.add(path)
            out.append({
                "id": f"wd:{tenant}:{path.rsplit('_', 1)[-1]}",
                "company": name,
                "title": j.get("title", ""),
                "location": j.get("locationsText") or "",
                "url": f"https://{host}/en-US/{site}{path}",
                "posted": _wd_posted(j.get("postedOn", "")),
                "source": "workday",
                "description": "",
            })
        if len(posts) < 20:
            break
        time.sleep(1)
    return out


def _wd_posted(s: str) -> str:
    # Workday says "Posted Today", "Posted Yesterday", "Posted 3 Days Ago", "Posted 30+ Days Ago"
    from datetime import date, timedelta
    s = s.lower()
    if "today" in s:
        return date.today().isoformat()
    if "yesterday" in s:
        return (date.today() - timedelta(days=1)).isoformat()
    m = re.search(r"(\d+)\+? days", s)
    if m:
        return (date.today() - timedelta(days=int(m.group(1)))).isoformat()
    return ""


# -------------------------------------------------------------------- Adzuna
# Kept small on purpose: Adzuna's free tier has low daily limits, so main.py
# only calls this every few hours (ADZUNA_EVERY_HOURS). 3 groups x 6 cities.
ADZUNA_QUERIES = [
    {"what": "analyst", "what_or": "investment portfolio credit fund research reporting monitoring operations"},
    {"what_or": "fintech trading hedging prediction crypto markets"},
    {"what": "entry level", "what_or": "finance investment analyst associate"},
]
ADZUNA_WHERE = ["New York", "San Francisco", "Los Angeles", "Boston", "Chicago", "Atlanta"]


ADZUNA_CALLS = [0]


def adzuna() -> list[dict]:
    """Broad discovery across job boards. Free key: developer.adzuna.com."""
    app_id, key = os.environ.get("ADZUNA_APP_ID"), os.environ.get("ADZUNA_APP_KEY")
    if not (app_id and key):
        return []

    def one(q_w):
        q, w = q_w
        ADZUNA_CALLS[0] += 1
        try:
            data = _get("https://api.adzuna.com/v1/api/jobs/us/search/1", params={
                "app_id": app_id, "app_key": key, **q, "where": w, "distance": 40,
                "max_days_old": 2, "sort_by": "date", "results_per_page": 50,
                "content-type": "application/json"})
        except Exception as e:  # noqa: BLE001
            print(f"adzuna {q}/{w}: {e}")
            return []
        return [{
            "id": f"az:{j['id']}",
            "company": (j.get("company") or {}).get("display_name", ""),
            "title": _text(j.get("title"), 200),
            "location": (j.get("location") or {}).get("display_name", ""),
            "url": j.get("redirect_url", ""),
            "posted": (j.get("created") or "")[:10],
            "source": "adzuna",
            "description": _text(j.get("description")),
        } for j in data.get("results", [])]

    import time
    out = []
    for q in ADZUNA_QUERIES:
        for w in ADZUNA_WHERE:
            out += one((q, w))
            time.sleep(2)  # stay well under 50 calls/minute
    return out


FETCHERS = {
    "greenhouse": greenhouse,
    "lever": lever,
    "ashby": ashby,
    "smartrecruiters": smartrecruiters,
}


def enrich(job: dict) -> dict:
    """Fill in the description for feeds whose list view leaves it out.
    Only called for the few postings that pass the keyword filter."""
    if job.get("description"):
        return job
    try:
        if job["source"] == "greenhouse":
            _, slug, jid = job["id"].split(":", 2)
            d = _get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{jid}")
            job["description"] = _text(d.get("content"), 4000)
        elif job["source"] == "smartrecruiters":
            _, slug, pid = job["id"].split(":", 2)
            d = _get(f"https://api.smartrecruiters.com/v1/companies/{slug}/postings/{pid}")
            secs = (d.get("jobAd") or {}).get("sections") or {}
            job["description"] = _text(" ".join((v or {}).get("text", "") for v in secs.values()), 4000)
        elif job["source"] == "workday":
            from urllib.parse import urlparse
            u = urlparse(job["url"])
            tenant = u.netloc.split(".")[0]
            site, path = u.path.split("/")[2], "/" + "/".join(u.path.split("/")[3:])
            r = requests.get(f"https://{u.netloc}/wday/cxs/{tenant}/{site}{path}",
                             headers={**UA, "Accept": "application/json"}, timeout=TIMEOUT)
            r.raise_for_status()
            job["description"] = _text((r.json().get("jobPostingInfo") or {}).get("jobDescription"), 4000)
    except Exception as e:  # noqa: BLE001
        print(f"enrich failed {job['id']}: {str(e)[:120]}")
    return job
