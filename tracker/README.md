# Iris Job Tracker

A local page to search every job Iris applied to, skipped, left for you, or only looked at. You can see each job's
link, its description, Iris's notes, the resume it sent, and every step Iris took on it.

```bash
python3 tracker/server.py --open        # http://localhost:8767
```

It needs only Python 3 (the standard library, SQLite with FTS5). It does not change Iris and cannot slow down an
application. It only **reads** Iris's files, answers on `127.0.0.1` only, and rebuilds its index in a low-priority
background process.

## What it searches

| Source | What it gives |
|---|---|
| `iris-applications.json` | every job Iris logged: status, company, title, link, notes, resume |
| `iris-sessions/*.json` | every step Iris took: the page, its title, Iris's thought, what it logged |
| `iris-postings.jsonl` | the job descriptions Iris read |
| resume folders (`~/Documents/Iris Resumes/<date> <company> - <title>/jd.txt`) | the description and resume for each tailored application |
| `emails.jsonl` (optional) | emails, e.g. application confirmations: one JSON object per line with `at`, `from`, `subject`, `snippet`, `link` |

Iris's history also finds jobs that are **missing from the applications log**:

- jobs Iris logged in a step that never reached the log;
- jobs where Iris saw the application go through (a "submitted" page, a "Withdraw application" button) but logged
  nothing.

These show as **Not in log**. The steps themselves are searched too, under "In Iris's history". If something was
never written down at all, the **Search Gmail too** link next to the results looks for the confirmation email.

## How the search works

The search is built so it does not miss jobs:

- Every word must appear somewhere: company, title, link, note, requisition id, description, or history.
- Part of a word matches: `found` finds *Foundry*, `sky` finds *SkyLark*.
- Words like `LLC`, `Inc` or `the` never rule a job out: `acme foundry llc` finds *Acme Foundry*.
- Misspellings are tried when nothing matches (`fondry` → *foundry*), and the page says so.
- If no job has every word, jobs with some of the words are shown, marked as such.
- Results are ranked by where the words matched (company, then title, then notes, then description), then by how
  recent the job is. Quoted words must match as a phrase: `"palantir foundry"`.

Filters: status (applied, needs you, skipped, failed, not in log, pages read), site, and time.

Keys: `/` to search, `↑` and `↓` (or `j` and `k`) to move between jobs, `Esc` to close a job.

## Options

| Flag / variable | Default |
|---|---|
| `--port`, `IRIS_TRACKER_PORT` | `8767` |
| `--iris`, `IRIS_DATA_DIR` | Iris's data folder (`~/Library/Application Support/Iris` on macOS) |
| `--resumes`, `IRIS_RESUMES_DIR` | `~/Documents/Iris Resumes` |
| `--extra`, `IRIS_TRACKER_EXTRA` | more postings files (JSON lines with `url`, `title`, `text`), separated by `:` |
| `--emails`, `IRIS_TRACKER_EMAILS` | `emails.jsonl` in the index folder |
| `--index` | `~/Library/Caches/Iris Tracker/index.db` (macOS), `~/.cache/iris-tracker/index.db` (others) |
| `IRIS_TRACKER_GMAIL_USER` | the mailbox the "Search Gmail too" link opens |

`python3 tracker/build_index.py` builds the index once without the page.

## Tests

```bash
python3 -m unittest discover tracker/tests
```
