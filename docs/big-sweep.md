# Notes from sweeping every public board

The board registry, the change log and the per-system limits come from a trial in December 2026: two sweeps of every Ashby, Lever and Greenhouse board in the [kalil0321/ats-scrapers](https://github.com/kalil0321/ats-scrapers) lists, about ten minutes apart. These notes record what the trial showed, so the rules in the code have their reasons next to them.

## Cost and speed

| Job system | Boards | Time | Data | Postings |
|---|---|---|---|---|
| Ashby | 4,172 | 48 s | 0.90 GB | 63,845 |
| Lever | 2,377 | 137 s | 0.92 GB | 69,995 |
| Greenhouse | 7,363 | 333 s at 24 parallel requests, 390 s at 8 | 0.21 GB | 198,510 |
| **Total** | **13,912** | **about 9 min** | **2.0 GB** | **332,350** |

- A sweep this size uses no AI tokens, so it can run every day.
- Ashby and Lever send full job descriptions (0.2 to 0.4 MB per board). Greenhouse sends titles only, which is why the Greenhouse detail call runs only for jobs that pass the free filters.
- Only 2.5% of the boards answered 404. The public lists are fresh.

## Rate limits

- Greenhouse answered 429 for 404 boards at 24 parallel requests, and still for 133 boards at 8. One short retry was not enough. Greenhouse now runs 6 boards at a time, and 429s retry with waits of 15 to 50 seconds.
- Workday answered 429 to one-at-a-time requests after a burst of about 40 boards. It runs one board at a time with a 3 second pause.
- Paylocity answered 429 for 7 of 40 boards at 8 parallel requests. It runs 2 at a time with a short pause.

## Dates

- Greenhouse `updated_at` was 14 or more days newer than `first_published` for 64% of matching roles (median gap: 33 days). Reading `updated_at` makes old roles look new. The tool reads `first_published`.
- Ashby resets `publishedAt` when a job is republished, so the change log compares job IDs, never dates.

## The change log

- In ten minutes, 107 postings appeared and 105 disappeared, on 123 of the 13,912 boards. A daily change set stays small.
- 15 of the 107 "new" postings were older than a week: boards drop and re-add postings between calls. So a job is removed only after it is missing from 2 sweeps in a row, and a job that comes back inside that window is not new.
- Almost all of the 523 Greenhouse "changes" were boards flipping between 200 and 429, not real changes. A board that answers 429 or does not answer keeps its last snapshot.

## Tagging boards by industry

- The keyword tagger (company name plus field words in titles and descriptions) agreed with hand-made health labels about 69% of the time.
- Hand-made labels were noisy too, in both directions.
- The tagger misses boards whose postings never use field words, or that post nothing. Greenhouse lists carry no descriptions, which makes this worse. The overrides file is for these boards.

## Noise on real ATS boards

Most roles that looked new and relevant after the first big sweep were noise:

- **Aggregators on ATS accounts:** job aggregators and VC talent networks run their own Lever or Ashby boards full of other companies' jobs. The registry blocklist skips them.
- **Title false matches:** "Production Technician" matched a title rule written as `\bproduct`. Title rules should end words with `\b` (the default now reads `\bproducts?\b`).
- **Companies outside the field** that a few field words pulled in. Raise `min_hits` or add overrides if this happens often.

## Reposts

The same role often comes back under a new job ID: reposted on the same board, listed on a second board, or kept on a renamed board. On one day's sweep the company-plus-title check caught 42 such reposts that the URL check missed. It matches company names with Inc, LLC and similar words removed, and also the board slug in the URL, because boards and the sent list spell companies differently.
