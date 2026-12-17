"""Grow the list of job boards automatically.

Takes company names (from config/seed_companies.yaml and from companies the
broad feed has surfaced) and finds each one's public job board on Greenhouse,
Lever, Ashby, SmartRecruiters or Workday. Found boards go to state/boards.json,
which main.py scans every run. Nobody has to maintain a watchlist by hand.

Run: python -m radar.discover
"""
from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlparse

import requests
import yaml

from . import sources

ROOT = Path(__file__).resolve().parent.parent
from .state import load, save, snapshot
PER_RUN = 400
UA = sources.UA
SUFFIXES = r"\b(inc|llc|lp|l\.p|ltd|corp|corporation|co|company|group|holdings|the|management|partners|capital|advisors|asset management|investments|financial|technologies|technology|labs)\b"


def full_slugs(name: str) -> set[str]:
    """Slugs built from the whole name, no words dropped. Boards on ATSs that
    don't publish a company name are only trusted on these."""
    w = re.sub(r"[^a-z0-9 ]+", "", name.lower().replace("&", " and ")).split()
    return {"".join(w), "-".join(w)}


def slugs(name: str) -> list[str]:
    base = re.sub(r"[^a-z0-9 ]+", "", name.lower().replace("&", " and "))
    short = re.sub(SUFFIXES, " ", base)
    out = []
    for s in (base, short):
        words = s.split()
        if not words:
            continue
        # A bare first word ("apollo", "blue") matches unrelated companies, so
        # only use it for one-word names.
        cands = ["".join(words), "-".join(words)] if len(words) > 1 else [words[0]]
        for cand in cands:
            if len(cand) >= 3 and cand not in out:
                out.append(cand)
    return out[:5]


def _ok(url, **kw) -> bool:
    try:
        r = requests.get(url, headers=UA, timeout=12, **kw)
        return r.status_code == 200
    except requests.RequestException:
        return False


def _gh_name_ok(slug: str, name: str) -> bool:
    """Greenhouse boards publish their company name; make sure it matches."""
    try:
        board = requests.get(f"https://boards-api.greenhouse.io/v1/boards/{slug}", headers=UA, timeout=12).json()
    except (requests.RequestException, ValueError):
        return True
    a = set(re.findall(r"[a-z0-9]+", (board.get("name") or "").lower()))
    b = set(re.findall(r"[a-z0-9]+", name.lower())) - {"inc", "the", "group", "llc"}
    return not a or bool(a & b)


def probe_simple(name: str) -> dict | None:
    strict = full_slugs(name)
    for s in slugs(name):
        try:
            r = requests.get(f"https://boards-api.greenhouse.io/v1/boards/{s}/jobs", headers=UA, timeout=12)
            if r.status_code == 200 and r.json().get("jobs") is not None and _gh_name_ok(s, name):
                return {"ats": "greenhouse", "slug": s, "name": name}
            if s not in strict:
                continue  # shortened names are only trusted on Greenhouse (name-checked)
            r = requests.get(f"https://api.lever.co/v0/postings/{s}", params={"mode": "json", "limit": 1},
                             headers=UA, timeout=12)
            if r.status_code == 200 and isinstance(r.json(), list) and r.json():
                return {"ats": "lever", "slug": s, "name": name}
            r = requests.get(f"https://api.ashbyhq.com/posting-api/job-board/{s}", headers=UA, timeout=12)
            if r.status_code == 200 and r.json().get("jobs"):
                return {"ats": "ashby", "slug": s, "name": name}
            r = requests.get(f"https://api.smartrecruiters.com/v1/companies/{s}/postings",
                             params={"limit": 1}, headers=UA, timeout=12)
            if r.status_code == 200 and r.json().get("totalFound", 0) > 0:
                return {"ats": "smartrecruiters", "slug": s, "name": name}
        except (requests.RequestException, ValueError):
            continue
    return None


WD_HOSTS = ["wd1", "wd5", "wd3", "wd12", "wd10", "wd2"]
WD_SITES = ["External", "Careers", "careers", "{T}Careers", "{T}", "External_Careers",
            "{T}_Careers", "jobs"]


def wd_verify(host: str, tenant: str, site: str) -> bool:
    try:
        r = requests.post(f"https://{host}/wday/cxs/{tenant}/{site}/jobs",
                          headers={**UA, "Content-Type": "application/json"},
                          json={"limit": 1, "offset": 0, "searchText": "", "appliedFacets": {}},
                          timeout=12)
        return r.status_code == 200 and "jobPostings" in r.json()
    except (requests.RequestException, ValueError):
        return False


def probe_workday(name: str) -> dict | None:
    for t in slugs(name)[:2]:
        if "-" in t:
            continue
        for wd in WD_HOSTS:
            host = f"{t}.{wd}.myworkdayjobs.com"
            try:
                r = requests.get(f"https://{host}/", headers=UA, timeout=12, allow_redirects=True)
            except requests.RequestException:
                continue
            if r.status_code >= 500 or r.status_code == 404 and "myworkdayjobs" not in r.url:
                continue
            # Root often redirects to /en-US/<site>
            parts = [p for p in urlparse(r.url).path.split("/") if p]
            guesses = [p for p in parts if p.lower() not in ("en-us", "en")][:1]
            guesses += [s.replace("{T}", t.capitalize() if s.startswith("{T}") else t) for s in WD_SITES]
            for site in dict.fromkeys(guesses):
                if wd_verify(host, t, site):
                    return {"ats": "workday", "host": host, "tenant": t, "site": site, "name": name}
    return None


def from_workday_url(url: str, name: str) -> dict | None:
    """Accepts any URL on a company's Workday site, e.g.
    https://nb.wd1.myworkdayjobs.com/en-US/NBCareers/job/..."""
    u = urlparse(url)
    if "myworkdayjobs.com" not in u.netloc:
        return None
    tenant = u.netloc.split(".")[0]
    parts = [p for p in u.path.split("/") if p and p.lower() not in ("en-us", "en")]
    if not parts:
        return None
    site = parts[0]
    if wd_verify(u.netloc, tenant, site):
        return {"ats": "workday", "host": u.netloc, "tenant": tenant, "site": site, "name": name}
    return None


# --------------------------------------------------- bulk directory import
# Open directory of ~31,000 company job boards found via Common Crawl and
# verified against each platform's API. CC BY 4.0, "StoreSignal ATS job boards
# directory", https://github.com/storesignalhq/ats-job-boards
DIRECTORY_URL = "https://raw.githubusercontent.com/storesignalhq/ats-job-boards/main/boards.csv"
SUPPORTED = ("greenhouse", "ashby", "lever", "smartrecruiters")
IMPORT_PER_RUN = 12000


def qualify(b: dict) -> dict | None:
    """Keep a board only if it currently has at least one job in one of the
    target cities (or US remote). Most of the directory is other countries or
    other places, and this keeps every scan fast."""
    from . import score
    import time
    for attempt in range(3):
        try:
            jobs = sources.FETCHERS[b["ats"]](b["slug"], b["name"])
            break
        except requests.HTTPError as e:
            if e.response is not None and e.response.status_code == 404:
                return False  # board gone
            time.sleep(2 * (attempt + 1))
        except Exception:  # noqa: BLE001
            time.sleep(2 * (attempt + 1))
    else:
        return None  # couldn't read it this time; try again next run
    hits = sum(1 for j in jobs if (j["location"] or "").strip() and score.location_ok(j["location"] or ""))
    return b if hits else False


def import_directory(have: set, tried_dir: set) -> list[dict]:
    import csv
    import io
    try:
        text = requests.get(DIRECTORY_URL, headers=UA, timeout=60).text
    except requests.RequestException as e:
        print(f"directory download failed: {e}")
        return []
    todo = []
    for r in csv.DictReader(io.StringIO(text)):
        if r["ats"] not in SUPPORTED or (r["ats"], r["slug"]) in have:
            continue
        key = f"{r['ats']}:{r['slug']}"
        if key in tried_dir:
            continue
        todo.append({"ats": r["ats"], "slug": r["slug"], "name": r["company_name"] or r["slug"]})
    todo = todo[:IMPORT_PER_RUN]
    found = []
    errors = 0
    with ThreadPoolExecutor(16) as ex:
        for b, ok in zip(todo, ex.map(qualify, todo)):
            if ok is None:
                errors += 1
                continue
            tried_dir.add(f"{b['ats']}:{b['slug']}")
            if ok:
                found.append(b)
    print(f"directory: checked {len(todo)} boards, {len(found)} have jobs in target cities, "
          f"{errors} unreadable (retried next run)")
    return found


JUNK = re.compile(r"\b(aba|behavior|behavioral|therapy|therapeutic|health|healthcare|clinic|hospital|"
                  r"care|medical|nursing|staffing|recruit\w*|talent|systems inc|solutions inc|"
                  r"school|university|college|church|restaurant|foods?)\b", re.I)


def probe(name: str) -> dict | None:
    return probe_simple(name) or probe_workday(name)


def main() -> None:
    seed = yaml.safe_load((ROOT / "config/seed_companies.yaml").read_text())
    boards = load("boards.json", [])
    tried = load("tried.json", [])
    candidates = load("candidates.json", [])
    have = {(b["ats"], b.get("slug") or b.get("tenant")) for b in boards}
    have_names = {b["name"].lower() for b in boards}

    def add(b):
        k = (b["ats"], b.get("slug") or b.get("tenant"))
        if b and k not in have:
            have.add(k)
            have_names.add(b["name"].lower())
            boards.append(b)
            print(f"+ {b['name']}: {b['ats']} {b.get('slug') or b.get('host') + '/' + b['site']}")

    # Exact boards given in the seed file.
    for ats in ("greenhouse", "lever", "ashby", "smartrecruiters"):
        for entry in seed.get(ats) or []:
            slug, name = (entry, entry) if isinstance(entry, str) else (entry["slug"], entry["name"])
            if (ats, slug) not in have:
                add({"ats": ats, "slug": slug, "name": name})
    for entry in seed.get("workday_urls") or []:
        name, url = entry["name"], entry["url"]
        if name.lower() in have_names or f"url:{url}" in tried:
            continue
        tried.append(f"url:{url}")
        b = from_workday_url(url, name)
        if b:
            add(b)
        else:
            print(f"? could not read Workday site for {name}: {url}")

    # Bulk import from the open directory.
    tried_dir = set(load("tried_directory_v2.json", []))
    for b in import_directory(have, tried_dir):
        add(b)
    save("tried_directory_v2.json", sorted(tried_dir))

    # Names to search for (Adzuna-surfaced names that look like clinics,
    # staffing agencies etc. are skipped).
    cands = [c for c in candidates if not JUNK.search(c)]
    names = [n for n in (seed.get("companies") or []) + cands
             if n.lower() not in have_names and n not in tried][:PER_RUN]
    with ThreadPoolExecutor(12) as ex:
        for n, b in zip(names, ex.map(probe, names)):
            tried.append(n)
            if b:
                add(b)

    # Drop boards that have failed for ~a day of runs straight.
    boards = [b for b in boards if b.get("fails", 0) < 96]
    save("boards.json", boards)
    save("tried.json", tried)
    snapshot("boards.json")
    write_coverage(boards, seed, tried, candidates)
    print(f"boards now {len(boards)}; searched {len(names)} names this run")


def write_coverage(boards, seed, tried, candidates) -> None:
    """COVERAGE.md: a readable list of everything being watched, rewritten
    on every discovery run."""
    from collections import defaultdict
    by = defaultdict(list)
    for b in boards:
        by[b["ats"]].append(b["name"])
    names = (seed.get("companies") or []) + candidates
    not_found = [n for n in names if n in tried and n.lower() not in {b["name"].lower() for b in boards}]
    out = ["# What Job Radar is watching", "",
           f"_Auto-generated by the discover job. {len(boards)} company job boards found "
           f"from {len(names)} company names; {len(not_found)} names had no public board we can read._", ""]
    for ats in sorted(by, key=lambda a: -len(by[a])):
        out += [f"## {ats.title()} ({len(by[ats])})", "", ", ".join(sorted(by[ats], key=str.lower)), ""]
    out += [f"## Names with no readable board yet ({len(not_found)})", "",
            "Usually Workday sites that block cloud servers, custom careers pages, or a name "
            "that didn't match. Their jobs can still arrive via Adzuna, LinkedIn or Handshake.", "",
            ", ".join(sorted(not_found, key=str.lower)), ""]
    (ROOT / "COVERAGE.md").write_text("\n".join(out))


if __name__ == "__main__":
    main()
