# job-radar

Sends a Telegram alert soon after a relevant entry-level finance, fintech or
prediction-market job is posted. No logins to any job site are used.

## What it scans, and how

| Source | How it's read | How often | What it covers |
|---|---|---|---|
| Company job boards on **Greenhouse, Lever, Ashby, SmartRecruiters** | The public JSON feed each company's careers page itself uses | Every scan | Every open job at each company found (see [COVERAGE.md](COVERAGE.md)) |
| Company job boards on **Workday** | Same, Workday's public careers API | Every scan | Only the few Workday sites that don't block cloud servers (CDPQ etc.) |
| **Adzuna** (paid API, £8/mo) | Keyword search, 3 searches x 6 cities, last 2 days, newest first | Every 3 hours | Postings aggregated from many job boards; also the main way new companies get found |
| **Handshake** | Your daily Handshake alert emails, relayed by a Google Apps Script in your Gmail (`email-relay/`) | Every 10 min (but Handshake only emails daily) | Whatever your saved Handshake searches match |
| **LinkedIn** | Not scraped (its terms ban that). Your LinkedIn job-alert emails are relayed by the same Gmail script | Every 10 min after the email lands | Whatever your saved LinkedIn searches match |

Adzuna searches (each run in New York, San Francisco, Los Angeles, Boston,
Chicago, Atlanta, 40-mile radius):
1. "analyst" + any of investment, portfolio, credit, fund, research, reporting, monitoring, operations
2. any of fintech, trading, hedging, prediction, crypto, markets
3. "entry level" + any of finance, investment, analyst, associate

## How the company list was built
0. **Bulk directory:** the open [StoreSignal ATS job boards directory](https://github.com/storesignalhq/ats-job-boards)
   (CC BY 4.0) lists ~31,000 company job boards found via Common Crawl. The
   ~10,800 on Greenhouse, Ashby, Lever and SmartRecruiters are each checked
   once; any board with at least one job in your cities (or US remote) is kept.
1. `config/seed_companies.yaml`: ~640 firms I listed by hand as a starting
   point: prediction markets and trading firms,
   fintechs, asset managers, private credit/PE, hedge funds, ratings and data
   firms, banks (non-IB seats), expert networks, and regional firms in your cities.
2. Every company that appears in an Adzuna result is added to the list too
   (names that look like clinics, staffing agencies, schools etc. are skipped).
3. The **discover** job (twice a day) guesses each name's job-board address
   on each platform and keeps the ones that answer. Greenhouse boards are
   checked against the company name they publish; elsewhere only exact-name
   matches are trusted, to avoid wrong companies.
4. The result is `state/boards.json`, summarised in [COVERAGE.md](COVERAGE.md).

## What counts as relevant
1. **Keyword filter** (`config/filters.yaml`), free and instant:
   - Location must mention one of your 6 cities (or nearby: Brooklyn, Jersey
     City, Palo Alto, Santa Monica, Cambridge...) or remote, or be blank.
   - Title must contain a finance/ops word (analyst, associate, operations,
     research, strategy, investment, portfolio, credit, markets, trading,
     risk, hedging, reporting, fund, analytics, AI, fintech, program, new grad...).
   - Title must not contain a seniority or wrong-function word (senior, VP,
     director, manager, lead, engineer, developer, intern, recruiter...).
2. **Claude** reads each posting that passes and scores it 0-10 against
   `config/profile.md` (your background, wanted roles, no-go roles, seniority,
   cities). 7+ = instant alert; 5-6 = 9 AM ET digest; below 5 = dropped.
   Postings older than 7 days are ignored.

## Alerts
Each alert: title, company, city, work mode, posted date, 3 bullets on the
job, pay, deadline and eligibility (when the posting states them), apply link
and which feed it came from. A usage report arrives at 10 PM ET: Claude spend
today/this month, estimated credits left, Adzuna calls used.

## Schedule
- scan: every 10 min, 6 AM-10:52 PM ET (`.github/workflows/scan.yml`)
- discover: 10:17 AM and 10:17 PM ET
- The first time a board is read, its existing postings are recorded silently.
- Run-to-run state (seen jobs) is kept in the Actions cache, not in git.

## Settings (repo Settings > Secrets and variables > Actions)
Secrets: `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `ANTHROPIC_API_KEY`,
`ADZUNA_APP_ID`, `ADZUNA_APP_KEY`, optional `PROFILE` (overrides profile.md).

Variables: `CLAUDE_MODEL` (default `claude-opus-5-5`; `claude-haiku-5-5` is
~40x cheaper), `CREDIT_BALANCE_USD` + `CREDIT_BALANCE_DATE` (e.g. `7.56`,
`2026-12-17`) to estimate credits left.

## Tuning
- What counts as relevant: edit `config/profile.md` in plain English.
- Too many / too few alerts: edit `config/filters.yaml`.
- Track a specific Workday site: add its URL under `workday_urls` in
  `config/seed_companies.yaml`.
