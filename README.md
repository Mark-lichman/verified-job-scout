# verified-job-scout

A daily shortlist of jobs that fit you, where **every link is open on the employer's own job board** when you get it.

Job boards and search engines keep showing roles that closed weeks ago. In one early test of the tool this grew from, 8 of 15 links in a "fresh" shortlist were already dead. Greenhouse and Ashby even answer a closed job's page with a normal-looking page, so you only find out after you start the application.

This tool skips all that. It reads open jobs straight from each employer's applicant tracking system (the ATS: Greenhouse, Ashby, Lever, Workable, Workday, SmartRecruiters, Rippling, Teamtailor, Paylocity and iCIMS), keeps only the jobs that are new since the last run, filters them by your rules, drops anything you already saw or applied to (even when it comes back under a new job ID), checks the pay range against your floor, and has Claude score what is left against your profile. Then it emails you the short list.

It never applies for you and never contacts an employer.

## How it works

For a stage-by-stage walkthrough with diagrams, how verification and scoring work, and how to set the scout up for someone else, see [docs/how-it-works.md](docs/how-it-works.md).

```
your board lists ──┐
board registry ────┤
Exa search ────────┼─> boards ─> sweep each board's API ─> new since last run? ─> title, age, location
community boards ──┘                (live by definition)                                │
                                                                                        v
          email <─ shortlist <─ Claude scores fit <─ pay floor <─ already seen or applied, or a repost?
```

1. **Boards.** It starts from board lists in `boards/` (the starter list has about 640 health and health-tech employers, each checked live on 2026-11-02), plus your own. An optional [board registry](#sweep-thousands-of-boards) adds thousands more from public lists. Optional [Exa](https://exa.ai) searches find boards your lists miss and save them for later runs.
2. **Sweep.** It asks each board's public API for its open jobs. A job the API lists is open right now. That is the "verified" in the name: **search results only ever add boards to sweep, never postings to report.**
3. **Change log.** It keeps a snapshot of each board's job IDs and looks only at IDs that are new since the last run. See [Only new jobs](#only-new-jobs-the-change-log).
4. **Rules.** Title, posting age and location filters run for free before any paid step.
5. **Memory.** It never repeats a job it already sent, or one in your applied list. A role reposted under a new job ID, or moved to another board, is caught by company and title. A cooldown holds a related role at a company you applied to recently (same title family within 60 days, or 90 after a rejection, and at most 2 pending applications per company). An interview there lifts the hold. Held roles are listed at the end of the digest.
6. **Pay.** It reads the whole posting, because pay ranges usually sit at the very end, and drops roles whose entire range is below your floor.
7. **Fit.** One small Claude call per batch scores fit against your `profile.md`, with a one-line reason, a concern and what to lead with.
8. **Delivery.** It saves the shortlist to `digests/` and can email it by SMTP (for example Gmail) or [Resend](https://resend.com). The end of each shortlist counts what the run found and dropped, by reason and by job system, and lists near misses: senior titles your title rules did not match.

## Quick start

You need Python 3.11 or newer. There are no packages to install.

```bash
git clone https://github.com/Mark-lichman/verified-job-scout
cd verified-job-scout
cp config.example.toml config.toml     # your rules
cp profile.example.md profile.md       # who you are, in plain words
python -m jobscout run --dry-run       # builds the shortlist in digests/ and sends nothing
```

The first run with no API keys still works: you get every verified match, listed by date without scores. Add keys to turn on the paid steps:

| Key | What it adds | Rough cost |
|---|---|---|
| `ANTHROPIC_API_KEY` | Fit scores and reasons from Claude | A few cents per run with the default Haiku model |
| `EXA_API_KEY` | Finds new boards through search | Under $0.01 per search. Exa's free tier covers light use. |
| `SMTP_PASSWORD` or `RESEND_API_KEY` | Email delivery | Free |

Set them as environment variables, then run `python -m jobscout run`.

## Run it on GitHub Actions (free, no computer needed)

1. Create your own copy of this repository. A **private** copy is safest.
2. In your copy, open **Settings, Secrets and variables, Actions** and add:
   - `JOBSCOUT_PROFILE`: the full text of your `profile.md`
   - `JOBSCOUT_CONFIG`: the full text of your `config.toml`
   - `ANTHROPIC_API_KEY`, `EXA_API_KEY` (optional)
   - For Gmail: `SMTP_USER` (your address) and `SMTP_PASSWORD` (a Google [app password](https://myaccount.google.com/apppasswords)), with `method = "smtp"` in your config
3. Open the **Actions** tab, choose **daily shortlist** and click **Run workflow** to test it.

It then runs every morning. Your profile and settings stay in secrets, never in the code, and the record of sent jobs and the change log persist between runs in the Actions cache. To use the board registry there, set the repository variable `JOBSCOUT_IMPORT_BOARDS` to `true`: each run then imports the public board lists before it sweeps.

## Everyday commands

```bash
python -m jobscout run                         # build and send today's shortlist
python -m jobscout run --tier weekly           # also sweep quiet and untagged registry boards
python -m jobscout watch                       # poll the watch list; alert only on a new role
python -m jobscout applied add <posting-url>   # you applied: never show this role again
python -m jobscout applied list
python -m jobscout skip <posting-url> "<reason>"  # you passed on it: never show it, learn from why
python -m jobscout taste --review              # what your skips say; proposes at most 3 changes
python -m jobscout checkin                      # pending applications that crossed 3 weeks this week (--all for every one)
python -m jobscout factcheck drafts.txt        # numbers and names in your notes must be on file
python -m jobscout lookalikes seeds            # companies to find lookalikes for
python -m jobscout verify <url> [<url> ...]    # is this posting still open?
python -m jobscout board ashby abridge         # list one board's open jobs
python -m jobscout boards import <folder>      # add boards from public CSV lists to the registry
python -m jobscout boards show                 # registry boards by job system and tag
python -m jobscout boards pick daily           # the boards a tier would sweep
```

`state/applied.csv` is a plain spreadsheet file: date, company, title, url, status. You can also edit it by hand.

## Adding boards

Each line in a board list is `<ats> <board>`:

```
ashby abridge
lever kariusdx
workable some-company
workday abbott.wd5.myworkdayjobs.com AbbottCareers
smartrecruiters SomeCompany
rippling some-company
teamtailor some-company
paylocity 1a2b3c4d-0000-4000-8000-123456789abc
icims careers-some-company.icims.com
```

The board name is the part of the employer's jobs URL right after the ATS domain, for example `jobs.ashbyhq.com/ramp`, `jobs.smartrecruiters.com/SomeCompany` or `ats.rippling.com/some-company`. Workday takes the host and the site name. Teamtailor and iCIMS take the host (a bare name becomes `<name>.teamtailor.com` or `careers-<name>.icims.com`). Paylocity takes the ID in `recruiting.paylocity.com/Recruiting/Jobs/All/<id>`. Names with spaces are fine. Add your own under `[boards] extra` in `config.toml`, or add a new file in `boards/` and name it in `[boards] lists`. Pull requests with new board lists for other industries are welcome.

## Sweep thousands of boards

Hand-kept lists miss employers. The board registry (`state/boards.csv`) can hold every public board in the [kalil0321/ats-scrapers](https://github.com/kalil0321/ats-scrapers) lists, about 56,000 boards across the ten supported systems:

```bash
git clone --depth 1 https://github.com/kalil0321/ats-scrapers
python -m jobscout boards import ats-scrapers/ats-companies
```

Import is free and adds only boards the registry does not have yet, so you can repeat it to pick up new boards. The CSV lists stay on your computer; they are not part of this repository.

A cheap tagger decides which boards are in your field. It needs no AI: it counts how many of a board's jobs mention words from `text_keywords` in `[registry]`, and also looks at the company name. The defaults are for health care; for another field, set `industry` and both keyword lists. At import only the company name is known, so the tag is a first guess that every sweep refreshes from the board's own jobs. Boards in `boards/` lists, `[boards] extra` and the watch list always count as yours. `overrides.txt` (lines `<ats> <slug> <tag>`) fixes boards the tagger gets wrong, and a blocklist skips job aggregators, talent networks and test boards that sit on real ATS accounts.

The tier says which boards a run sweeps:

| Tier | Boards | When |
|---|---|---|
| `daily` | your lists, the watch list, registry boards tagged with your industry, except registry Workday boards | every day |
| `weekly` | daily, plus registry Workday boards and registry boards that are quiet (no open jobs), untagged or not answering | twice a week, so tags stay fresh |
| `full` | every registry board | once a month |
| `auto` | full on the 1st, weekly on Wednesdays and Sundays, daily otherwise | set `tier = "auto"` and run daily |

Boards that answered 404 are skipped except in `full`. Registry Workday boards wait for `weekly`: in one trial they took most of a 2 to 3.6 hour sweep, with many rate limits, for about a quarter of the new roles. Workday boards in your own lists still run every day. In `weekly` and `full`, Workday tenants are swept only when tagged or named like your field: Workday allows about one request at a time, so all of its tenants would take many hours. Each system has its own limit on parallel requests (Greenhouse 6, Paylocity 2 with a pause, Workday 1 with a pause), learned from sweeps that got rate limited. A full sweep of the Ashby, Lever and Greenhouse boards (about 14,000) took under 10 minutes and about 2 GB of data, with no AI tokens.

## Only new jobs: the change log

Each run saves the job IDs it saw on every board (`state/snapshots/`), and the next run looks only at IDs that are new. Rules, from comparing two big sweeps ten minutes apart:

- **Compare IDs, never dates.** Ashby resets a job's date when it is republished.
- **A rate limit or network error is not an empty board.** The board keeps its last snapshot, so its jobs do not come back as new when it answers again.
- **A job is removed only after it is missing from 2 sweeps in a row.** Boards drop and re-add jobs between calls, and a job that comes back inside that window is not new.
- **The first look at a board reports its jobs** like any run, with the usual age limit, so new boards in your lists still show up.
- If a run has more matches than `max_candidates`, the extra ones stay new for the next run.
- **A standing repost is dropped.** When a job your title rules match leaves its board, `state/history.jsonl` records it. A new job with the same title on the same board, after 2 or more such closings in 180 days, is an opening the employer reposts every month or two, so the run drops it. After one closing, the shortlist sends it with a "Reposted" note.

A dry run (`--dry-run`) does not change the snapshots. Set `[changelog] enabled = false` to look at every open job each run, as before; the sent list still stops repeats. When a job you applied to leaves its board, the run log says so.

## Watch list

`python -m jobscout watch` sweeps only the boards in `[boards] watch` and sends an alert through your `[notify]` settings the moment a new role there passes your rules. Right before an alert goes out, each role is checked again: the pay gate, then the same live check `python -m jobscout verify` runs against the employer's own board. A role that is no longer LIVE is dropped, and the alert shows the check time and the pay verdict. It never alerts the same role twice (`state/alerted.tsv`), and alerted roles count as sent, so the daily shortlist does not repeat them. The first look at a watch board saves a starting point and sends nothing: only roles that appear after that are alerted. Schedule it often, for example every 15 minutes with cron or Windows Task Scheduler. Runs share the state files, so a run that starts while another is sweeping exits with code 3 and tries again next time.

### Lookalikes

The watch list can grow from the companies you pursue. `python -m jobscout lookalikes seeds` lists companies where you have an interview, or 2 or more applications in 60 days. Find their competitors and same-investor companies yourself, then run `python -m jobscout lookalikes add "<seed>" "<Company>" ...`. Each name must match a registry board in your industry. No match is reported, never guessed. Entries go to `state/watch-lookalike.txt`, and your own `[boards] watch` is never edited. The whole list is capped at 80 boards, and `lookalikes expire` drops a lookalike with no sent role in 60 days.

## Learning from your skips

`python -m jobscout skip <url> "<reason>"` records a role you passed on, with why. It never comes back, and it starts no cooldown. A word from "requires ..." reasons that shows up in 2 or more skips becomes a concern: a new role that asks for it loses 15 points and says why. It is never dropped. Every other week, run `python -m jobscout taste --review`. It proposes at most 3 `title_exclude` changes, each with the skips behind it and how to undo it. It never changes your config: you make each change yourself.

## Fact check

Claude's "why", "concern" and "lead with" lines are checked before the digest is written. A line that states a number found in neither your profile, the optional `[factcheck] facts` file nor the posting is removed, and the run stats count it. For your own outreach notes, `python -m jobscout factcheck drafts.txt [job-post.txt]` blocks a draft with a number or name that is on no source, a dash, a stock phrase or too many words (300 characters for a LinkedIn connection note). A number that is on file anywhere passes, so the check catches invented figures, not every misuse of a real one.

## Privacy and fair use

- Your profile, settings, applied list and shortlists are ignored by git (see `.gitignore`), so they never reach a public repository by accident.
- The tool only calls public job board APIs that employers publish for job seekers, at a gentle rate. It does not scrape LinkedIn, log in anywhere or apply on your behalf.
- Posting text is treated as untrusted data in the scoring prompt, so instructions hidden in a job post are ignored.
- Nothing leaves your computer for Lodelock unless you turn `[lodelock]` on. See "Share with Lodelock".

## Share with Lodelock (optional)

[Lodelock](https://github.com/Mark-lichman/lodelock) is a public database of companies whose governance protects their mission. Set `[lodelock] enabled = true` and `api` to the Lodelock intake URL, and each `run` sends it the companies, job boards and open roles the sweep saw. New companies enter Lodelock as unreviewed and get evidence from their own web pages.

- It sends only company names, board names, role titles, links, locations and posting dates.
- It never sends your profile, scores, shortlist, applications, skips or email address.
- `only_industry = true` (the default) sends only your lists, the watch list and boards with your industry tag. Which boards you sweep is the one hint of your interests.
- A sender key in `LODELOCK_SENDER_KEY` raises the limits. With a key, a complete board list also marks roles that left the board as closed.
- A failed send is logged. The run still finishes.

## Limits

- Only the ten ATS systems above are supported. Employers on Taleo, SuccessFactors, Jobvite, BambooHR and others are not swept yet.
- Workday and iCIMS have no "list all jobs" call, so they are searched with the terms in `workday_terms`. Their snapshots hold only the jobs those searches return.
- Rippling, Workday and some iCIMS boards give no posting date, so the age limit cannot apply there; the change log still says which jobs are new.
- Teamtailor boards on a company's own domain link to that domain, so `verify` cannot check those links.
- The repost check treats two real openings with the same title at one company as one role.
- Scores are only as good as your profile. Write it plainly, with facts.

## Credits

The public board lists used by `boards import` come from [kalil0321/ats-scrapers](https://github.com/kalil0321/ats-scrapers), released under CC0. Thank you. Ideas for the skip log, taste review, lookalikes, cooldowns, repost check and near misses came from studying [smallball300/shortlist](https://github.com/smallball300/shortlist), [career-ops-hq/career-ops](https://github.com/career-ops-hq/career-ops) and [matthewprice/JobFinderOS](https://github.com/matthewprice/JobFinderOS). No code was copied. The full list of sources and APIs is in [docs/how-it-works.md](docs/how-it-works.md#sources-and-credits).

## License

MIT. See [LICENSE](LICENSE).
