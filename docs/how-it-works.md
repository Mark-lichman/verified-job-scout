# How the scout works, and how to set it up for someone else

This page explains each stage of a run, then goes deeper on the three parts people ask about most: the full sweep, verification and scoring. The last part shows how to set the scout up for another person's resume and preferences. The [README](../README.md) has the full command list, and [big-sweep.md](big-sweep.md) has the measurements behind the sweep rules.

## The short version

The scout reads open jobs straight from employers' own job boards, keeps the new ones that fit your rules, and emails you a short, scored list. Every link in that list came from the employer's board during the same run, so it was open when you got it.

It runs three loops:

| Loop | Command | How often | What you get |
|---|---|---|---|
| Daily shortlist | `python -m jobscout run` | once a day | an email with up to 15 scored roles |
| Watch list | `python -m jobscout watch` | every 15 minutes or so | an alert the moment a new role opens at a company you care most about |
| Your feedback | `applied`, `skip`, `taste`, `lookalikes` | when you act on a role | fewer repeats, better scores and a watch list that grows from your own choices |

## The daily run, stage by stage

```mermaid
flowchart TD
    subgraph S1["1. Boards: where to look"]
        L["Board lists in boards/ and your config"]
        R["Board registry, optional: thousands of public boards"]
        X["Exa search, optional: finds boards your lists miss"]
    end

    S1 --> SW["2. Sweep: ask each board's own API for its open jobs"]
    SW --> CL["3. Change log: keep only job IDs new since the last run"]
    CL --> RU["4. Rules: title, age, location, industry tag"]
    RU --> ME["5. Memory: drop jobs already sent, applied to or reposted"]
    ME --> CD["6. Cooldown: hold related roles at companies you applied to recently"]
    CD --> PAY["7. Pay: read the full posting, drop ranges below your floor"]
    PAY --> SC["8. Fit: Claude scores each role against profile.md"]
    SC --> FC["9. Fact check: remove any Claude line with a number not on file"]
    FC --> TS["10. Concerns: lower the score of roles that ask for what you keep skipping"]
    TS --> OUT["11. Shortlist: save to digests/ and email it"]

    CD -. "held roles listed at the end" .-> OUT
    RU -. "near misses listed at the end" .-> OUT
```

Stages 1 to 7 cost nothing but bandwidth. Only stage 8 calls a paid AI model, and only for the roles that passed every free stage.

| Stage | What it does | Why it is there | Where you change it |
|---|---|---|---|
| 1. Boards | Builds the list of employer job boards to sweep. | Search results go stale. A board list does not. | `[boards]`, `[registry]`, `[discovery]` |
| 2. Sweep | Calls each board's public API (Greenhouse, Ashby, Lever and 7 more). | A job the API lists is open right now. | Board lists and the tier |
| 3. Change log | Compares today's job IDs with the last run's. | You see each job once, the day it appears. | `[changelog]` |
| 4. Rules | Applies your title, age and location rules, and skips boards outside your field. | These checks are free, so they run before anything paid. | `[search]`, `[registry] industry` |
| 5. Memory | Drops jobs already sent or applied to, including reposts under a new job ID, and titles that closed 2 or more times on the same board in 180 days. | Reposts are common: one day's sweep caught 42. | `state/applied.csv`, `state/history.jsonl` |
| 6. Cooldown | Holds a role in the same title family at a company you applied to within 60 days (90 after a rejection), or where you have 2 pending applications. | A second application to the same team rarely helps. An interview lifts the hold. | `[cooldown]` |
| 7. Pay | Reads the whole posting and drops it if the entire pay range is below your floor. | Pay ranges usually sit at the very end of a posting. | `[pay] floor` |
| 8. Fit | Claude scores each role from 0 to 100, with a reason, a concern and what to lead with. | It reads your profile, not keywords. | `profile.md`, `[scoring]` |
| 9. Fact check | Removes a Claude line if it states a number found in neither your profile, your facts file nor the posting. | An invented figure about you is worse than no line. | `[factcheck]` |
| 10. Concerns | If you skipped 2 or more roles for the same requirement, a new role that asks for it loses 15 points and says why. It is never dropped. | Your skips teach the scout what you do not want. | `[taste]` |
| 11. Shortlist | Writes Markdown and HTML to `digests/`, emails it and records what was sent. | The stats at the end count what was found and dropped, by reason. | `[notify]` |

A dry run (`run --dry-run`) does every stage but sends nothing and changes no state. You can repeat it as often as you like while you tune the rules.

## The full sweep

A sweep asks each board's API for its open jobs. The tier (the size of a run) decides which boards a run sweeps:

| Tier | Boards swept | Typical use |
|---|---|---|
| `daily` | your board lists, the watch list, and registry boards tagged with your industry, except registry Workday boards | every day |
| `weekly` | daily, plus registry Workday boards and registry boards that are quiet (no open jobs), untagged or not answering | twice a week, so tags stay fresh |
| `full` | every board in the registry, including ones that answered 404 before | once a month |
| `auto` | full on the 1st, weekly on Wednesdays and Sundays, daily on other days | set `tier = "auto"` and schedule a daily run |

### Where the boards come from

- **Board lists** in `boards/`. The starter list holds about 640 health care employers.
- **Your own boards** under `[boards] extra` and `[boards] watch`.
- **The board registry** (`state/boards.csv`). `boards import` fills it from the public [ats-scrapers](https://github.com/kalil0321/ats-scrapers) lists, about 56,000 boards.
- **Discovery.** Exa search and the optional community boards add boards. They never add postings.

### How a registry board gets tagged

The registry has far more boards than any one person needs. A free keyword tagger (no AI) decides which boards are in your field:

1. At import, only the company name is known. A name that matches `name_keywords` is a first guess.
2. Each sweep counts the board's jobs whose title, department or text match `text_keywords`.
3. If `min_hits` jobs match (or `min_share` of them), the board gets your industry tag.
4. A board with no open jobs is tagged `quiet`. A board that answers 404 is marked gone.
5. Lines in `overrides.txt` (`<ats> <slug> <tag>`) win over the tagger.

Boards in your own lists and on the watch list always count as yours, whatever their tag.

### Staying polite

Each job system gets its own limit, learned from sweeps that were rate limited (told to slow down, HTTP 429):

| System | Parallel requests | Pause after each board |
|---|---|---|
| Greenhouse | 6 | none, but a 429 waits 15 to 50 seconds and retries |
| Workday | 1 | 3 seconds |
| Paylocity | 2 | 0.5 seconds |
| The rest | a small pool | none |

A rate limit or network error never counts as an empty board. The board keeps its last snapshot, so its jobs do not come back as "new" later. Only one run touches the state files at a time. A second run exits with code 3.

### What a full sweep costs

A sweep of about 14,000 Ashby, Lever and Greenhouse boards took about 9 minutes and 2 GB of data. It used no AI tokens. Workday and iCIMS are slower: they have no "list all jobs" call, so the scout searches them with `workday_terms`. In weekly and full sweeps, Workday tenants are swept only if they are tagged or named like your field.

## Verification

"Verified" means the scout never reports a job it has not seen open on the employer's own board. It checks in three places.

```mermaid
flowchart LR
    S["Search results and community boards"] -- "add boards only" --> B["Boards to sweep"]
    B --> A["1. Sweep: the board's API lists the job now"]
    A --> D["Daily shortlist"]
    A --> W["Watch candidate"]
    W --> V["2. Re-check on the employer's board seconds before the alert"]
    V -- "LIVE" --> AL["Alert, with the check time"]
    V -- "DEAD or UNKNOWN" --> X["Dropped and counted"]
    U["Any link you paste"] --> C["3. verify command"]
    C --> R["LIVE, DEAD, AGGREGATOR or UNKNOWN"]
```

1. **The sweep itself.** A posting reaches the shortlist only if the board's API listed it in this run. Search results never become postings.
2. **Watch alerts.** A board list can be minutes old. Right before an alert goes out, each role is checked again, and only a LIVE role is sent.
3. **`python -m jobscout verify <url>`.** Use it for any link, for example one a recruiter sent you.

The check differs by system, because some boards hide a closed job behind a normal-looking page:

| System | How `verify` checks | A closed job looks like |
|---|---|---|
| Greenhouse | asks the job API for that job ID | 404 |
| Ashby, Lever, Workable, Rippling, Teamtailor | reloads the whole board and looks for the job ID | the ID is missing |
| Workday | asks the job detail API | 404, or no job details |
| SmartRecruiters | asks the posting API | `active: false`, or 400, 404 or 410 |
| Paylocity | loads the job page | a redirect to "JobNotFound" with HTTP 200 |
| iCIMS | loads the job page | 404 or 410, or no job content block |
| Job aggregators | never checked as live | always AGGREGATOR: find the employer's own posting |

UNKNOWN means the board did not answer. It is not the same as closed, so try again later.

## Scoring

Scoring is the only paid step. It needs `ANTHROPIC_API_KEY`. Without it, matches are listed by date with no scores.

### What Claude sees

- **The profile**, from `profile.md`, in full.
- **Each posting**: title, company, location, pay, posting date and text. If the text is over 3,500 characters, the scout keeps the first 2,500 (the role) and the last 1,000 (requirements, pay and location rules).
- **8 postings per call**, up to `max_candidates` (40) per run. That cap keeps cost predictable.

Posting text is marked as untrusted data. Claude is told never to follow instructions found inside a posting.

### What Claude returns

| Field | Meaning |
|---|---|
| `score` | 0 to 100. 85 and up: strong match, apply today. 70 to 84: one gap. 55 to 69: real gaps. Below 55: weak fit. |
| `why` | the strongest reason the role fits |
| `concern` | the biggest gap or risk |
| `lead_with` | what to stress when you apply |
| `drop` | set only if the role breaks a rule in the profile, for example a location it rules out |

Claude is told to use only facts in the profile and the posting, and never to invent experience.

### After the score

1. A role with a `drop` reason leaves the list.
2. The fact check removes any `why`, `concern` or `lead_with` line with a number that is on no source.
3. Concern terms from your skips take 15 points off roles that ask for them.
4. The list is sorted by score and cut to `max_results` (15).
5. The digest groups roles into Tier A (70 and up, "apply today"), Tier B (55 and up, "worth a look") and Tier C.

A run with the default Haiku model costs a few cents. The run stats at the end of each digest show the tokens used.

## The watch list

The watch list is a short list of boards you care about most. `watch` sweeps only those boards, with the same rules, memory and pay check as the daily run, then verifies each role again before the alert. It never alerts the same role twice. An alerted role does not appear again in the daily shortlist.

The first look at a new watch board saves a starting point and sends nothing. After that, only roles that open later trigger an alert.

## How your actions feed back

```mermaid
flowchart LR
    SL["Shortlist or alert"] --> YOU{"You decide"}
    YOU -- "applied add url" --> AP["state/applied.csv"]
    YOU -- "skip url reason" --> AP
    AP --> M["Memory: the role never comes back"]
    AP --> CD["Cooldown: related roles held for a while"]
    AP --> TA["Taste: concern terms from your skip reasons"]
    TA --> RV["taste --review: proposes title rule changes. You edit config yourself."]
    AP --> LS["lookalikes seeds: companies you pursue"]
    LS --> LA["lookalikes add: similar companies' boards join the watch list"]
    LA --> W["Watch list"]
    M --> SL
    CD --> SL
    TA --> SL
    W --> SL
```

- **Nothing changes your config for you.** The taste review proposes at most 3 changes, each with the evidence and how to undo it.
- **Lookalikes are never guessed.** You name the companies. Each must match a registry board tagged with your industry, or it is reported as not found.
- **Keep statuses current.** If an application moves on, set its status in `state/applied.csv` to `interview` or `rejected`. The cooldown uses the status to pick its window.

## Set it up for someone else

Each person needs their own copy: their own folder, or their own private GitHub repository. The `state/` folder holds their applied list and history, so two people must never share one.

### 1. Try it with no keys

```bash
git clone https://github.com/Mark-lichman/verified-job-scout
cd verified-job-scout
cp config.example.toml config.toml
cp profile.example.md profile.md
python -m jobscout run --dry-run
```

You need Python 3.11 or newer and nothing else. Open the newest file in `digests/` to see the result.

### 2. Turn their resume into a profile

`profile.md` is the only thing the scorer knows about the person. Build it from their resume and a short talk with them:

| Profile section | Take it from | Example |
|---|---|---|
| Who I am | the resume summary and the last 2 or 3 roles | "Backend engineer, 8 years, the last 4 on billing systems at a solar company." |
| What I want | a conversation, not the resume | titles, company stage, field, location, remote or not |
| Rules | their dealbreakers | "No roles that need a security clearance." "No on-call rotations." |
| Strengths to lead with | the 2 or 3 resume results they are proudest of | "Cut invoice errors by half by rebuilding the billing pipeline." |

Write facts, not adjectives. The scorer never adds experience the profile leaves out, so a missing skill shows up as a concern.

### 3. Add a facts file

The fact check compares numbers in Claude's lines with the profile and an optional facts file. Put each resume claim on its own line:

```
Cut invoice errors from 4% to 2% in 2024.
Led a team of 6 engineers.
[estimate] Served about 1,200 customers.
```

Set `facts = "facts.md"` under `[factcheck]`. Tag rough figures `[estimate]`. A draft that states an estimate as a plain fact is blocked.

### 4. Turn their preferences into config

| Preference | Setting in `config.toml` |
|---|---|
| Target titles | `[search] title_include`, `title_exclude`, `workday_terms` |
| Field or industry | `[registry] industry`, `name_keywords`, `text_keywords`, and `[boards] lists` |
| Location | `[search] location_include`, `remote_ok`, `location_exclude` |
| Pay | `[pay] floor`, the yearly base in US dollars |
| Freshness | `[search] max_age_days` |
| Dream companies | `[boards] watch` |
| How many roles a day | `[scoring] max_results` |
| Dealbreakers the rules cannot express | the Rules section of `profile.md` |

This example is a senior backend engineer looking at climate and energy companies:

```toml
[search]
title_include = ["\\b(senior|staff|principal)\\b.*\\b(backend|software|platform) engineer\\b"]
title_exclude = ["manager", "intern", "frontend", "sales"]
workday_terms = ["backend engineer", "software engineer", "platform engineer"]
location_include = ["Denver", "Boulder"]
remote_ok = true

[registry]
industry = "energy"
name_keywords = ["energy", "solar", "power", "grid", "battery"]
text_keywords = ["\\b(renewables?|solar|wind farm|grid|utilit(y|ies)|battery storage|decarboni[sz]ation)\\b"]

[boards]
lists = []          # the starter list is health care, so use the registry instead

[pay]
floor = 170000
```

End each word in a title rule with `\\b`. Without it, `product` also matches "Production Technician".

### 5. Fill the board registry

If no starter list covers their field, import the public lists and let the tagger find the right boards:

```bash
git clone --depth 1 https://github.com/kalil0321/ats-scrapers
python -m jobscout boards import ats-scrapers/ats-companies
python -m jobscout run --tier weekly --dry-run
python -m jobscout boards show
```

The weekly tier sweeps untagged boards, so their tags fill in from their own job posts. If the tagger gets a board wrong, add a line to `overrides.txt`.

### 6. Tune with dry runs

Run `run --dry-run` and read the end of the digest:

- **The drop counts** say which rule removed the most roles.
- **The near misses** are senior titles your title rules did not match. Add the good ones to `title_include`.
- **The per-system lines** show boards that were gone or rate limited.

Repeat until the list looks right, then add keys and a schedule.

### 7. Add keys and schedule it

| Key | Turns on | Cost |
|---|---|---|
| `ANTHROPIC_API_KEY` | fit scores, reasons and the fact check on them | a few cents a run with Haiku |
| `EXA_API_KEY` | board discovery through search | under 1 cent a search |
| `SMTP_PASSWORD` or `RESEND_API_KEY` | email | free |

The simplest schedule is GitHub Actions. Copy the repository as a **private** repository, store the profile and config as secrets, and the included workflow runs every morning. The [README](../README.md#run-it-on-github-actions-free-no-computer-needed) has the steps. On a computer, use cron or Windows Task Scheduler with `tier = "auto"`.

### 8. A weekly routine for them

| When | Do this |
|---|---|
| Each morning | Read the shortlist. For each role, run `applied add <url>` or `skip <url> "<reason>"`. |
| When an application changes | Set its status in `state/applied.csv` to `interview` or `rejected`. |
| Every Monday | Run `checkin`. It lists pending applications that crossed three weeks this week. Follow up, or set the status. |
| Every other week | Run `taste --review` and accept or ignore its proposals. |
| Every month | Run `lookalikes seeds`, research similar companies, then run `lookalikes add`. |
| Before sending a note | Put drafts in a file and run `factcheck drafts.txt`. |

A skip with a reason teaches the scout. A skip without one teaches it nothing.

## What it will not do

- It never applies for anyone and never contacts an employer.
- It never reports a posting found only in search results. Search adds boards, never postings.
- It never changes the config, profile or watch list on its own, except to add the lookalikes you name.
- It does not scrape LinkedIn or log in anywhere.

## When something looks wrong

| Symptom | Likely cause | Fix |
|---|---|---|
| The shortlist is empty | Title rules too narrow, or nothing new since the last run | Read the near misses and drop counts at the end of the digest |
| Roles from the wrong field | The tagger marked a board as in your field | Add an override line with the tag `other` |
| A role you applied to came back | It is not in `state/applied.csv`, or the company name differs | Run `applied add <url>` |
| `watch` exits with code 3 | Another run holds the state files | Nothing. It tries again next time. |
| Scores feel off | The profile is vague | Rewrite it with facts and clear rules |

## Sources and credits

### Data

- **[kalil0321/ats-scrapers](https://github.com/kalil0321/ats-scrapers)** (CC0). Its public board lists fill the board registry through `boards import`, about 56,000 boards. The lists stay on your computer and are not part of this repository.

### Projects we studied

We read these open-source job search projects for ideas. No code was copied from them. Each idea was rebuilt here with its own rules and tests.

| Project | What we studied | What it shaped here |
|---|---|---|
| [smallball300/shortlist](https://github.com/smallball300/shortlist) | its taste log, taste review and lookalike watch list | the skip log, `taste --review` with its cap of 3 proposals and an undo for each, and `lookalikes` |
| [career-ops-hq/career-ops](https://github.com/career-ops-hq/career-ops) | `re_apply_windows`, `detect-reposts.mjs` and its board registry of 37 job systems | the cooldown, the repost check by company and title, and exact board IDs per system |
| [matthewprice/JobFinderOS](https://github.com/matthewprice/JobFinderOS) | `classify.py` and `discover.py` | near misses, and the rule that a rate limit means "try again later", never "no board" |

### APIs the scout calls

Every job system API below is public and published for job seekers. None needs a login or a key.

| Service | Endpoint | Used for |
|---|---|---|
| Greenhouse | `boards-api.greenhouse.io/v1/boards/<board>/jobs` | sweep, posting detail, `verify` |
| Ashby | `api.ashbyhq.com/posting-api/job-board/<board>` | sweep, `verify` |
| Lever | `api.lever.co/v0/postings/<board>` | sweep, `verify` |
| Workable | `apply.workable.com/api/v1/widget/accounts/<board>` | sweep, `verify` |
| Workday | `<host>/wday/cxs/<tenant>/<site>/jobs` | search sweep, posting detail, `verify` |
| SmartRecruiters | `api.smartrecruiters.com/v1/companies/<board>/postings` | sweep, posting detail, `verify` |
| Rippling | `ats.rippling.com/api/v2/board/<board>/jobs` | sweep, `verify` |
| Teamtailor | `<host>/jobs.rss` | sweep, `verify` |
| Paylocity | `recruiting.paylocity.com/Recruiting/Jobs/All/<id>` | sweep, `verify` |
| iCIMS | `<host>/jobs/search` and `<host>/jobs/<id>/job` | search sweep, `verify` |
| [Anthropic Messages API](https://docs.anthropic.com/en/api/messages) | `api.anthropic.com/v1/messages` | fit scores (optional, needs a key) |
| [Exa](https://exa.ai) | `api.exa.ai/search` | board discovery (optional, needs a key) |
| [Resend](https://resend.com) | `api.resend.com/emails` | email (optional) |
| SMTP, for example Gmail | your mail server | email (optional) |
| [Mind the Product](https://www.mindtheproduct.com) | `mindtheproduct.com/api/jobs/list` | community board discovery, off by default. Check its terms before you turn it on. |
