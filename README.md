# California Attorney Discipline Lookup

Type a lawyer's name or California State Bar number. The app finds every public discipline document it can, has Claude read each one, and produces a plain-English report: what the lawyer did, which rules they broke, what discipline they got, and a timeline across all cases.

## Why this is needed

The State Bar keeps discipline documents in two places, and neither is easy to use:

1. **The attorney profile** (`apps.calbar.ca.gov`) lists each discipline case number. For some older cases it links a PDF or two. For recent cases it usually links nothing.
2. **The State Bar Court case portal** (`discipline.calbar.ca.gov`) holds the actual filings: notices of charges, stipulations, decisions, Supreme Court orders. To use it you copy each case number, add an `SBC-` prefix for cases from 2019 on, search, open the case, and click through a document viewer one filing at a time.

This app does all of that for you. For example, Jack Huu-Chinh Nguyen (#249657) was disbarred in 2024 and his profile links no documents, but the app finds 18 filings on the portal and reviews the 10 that have substance.

## How it works

```
name or bar number
  → profile page: status, discipline history table, case numbers
  → for each case: search the portal (adding SBC- where needed) and open the docket
  → skip procedural filings (certificates of service, notices of assignment, cost certificates…)
  → download the substantive PDFs (decisions and orders first)
  → Claude reads each PDF, scanned pages included, and writes a summary with page citations
  → Claude writes an overall report: bottom line, timeline, each matter, patterns, gaps
```

PDFs linked on the profile are used only for cases the portal doesn't have.

## Setup

You need Python 3.10+ and access to the Claude API.

```bash
pip install -r requirements.txt
ant auth login          # or: export ANTHROPIC_API_KEY=sk-ant-...
```

`ant auth login` signs you in through your browser with a Claude Console account (separate from a claude.ai subscription), so you don't need to handle a key. Alternatively, create an API key at console.anthropic.com and set `ANTHROPIC_API_KEY`.

If you use Claude Code and it warns that its own `/login` is expiring, run `/login` there first. Otherwise Claude Code can switch to the Console sign-in and bill that account.

## Run it

**Web app**

```bash
uvicorn app.main:app --port 8000
```

Open http://localhost:8000. Search by name to pick from the matches, or enter a bar number to go straight to the report. A report takes a few minutes, mostly while Claude reads the documents; the page shows progress as it goes. If you already have PDFs, you can upload them at the bottom of the page instead.

**Command line**

```bash
python -m app.cli 249657                    # full report, printed as Markdown
python -m app.cli "Jack Nguyen"             # lists matches if there's more than one
python -m app.cli 249657 --profile-only     # what the profile shows, no Claude calls
python -m app.cli 249657 --json out.json    # also save every summary and source link
```

## Cost

The app uses Claude Opus 5.5 ($4 per million input tokens, $20 per million output). A PDF page is roughly 1,500–3,000 input tokens. Rough estimates:

- an attorney with one small case: under $0.50
- a typical recent case with about 10 substantive filings: $1–3
- several large cases: more

To cap cost, each case reviews at most 12 documents, most important first (`max_docs_per_case` in `app/pipeline.py`). The report lists any substantive filings that weren't reviewed. Downloaded PDFs are cached in `.cache/`, so a rerun doesn't download them again, though it does summarize them again.

## Accuracy and limits

- **Summaries are machine-generated.** The prompts tell Claude to separate allegations from findings, cite pages, and not guess. Still, check the original document before relying on anything, especially in anything you file or publish.
- A Notice of Disciplinary Charges contains allegations only. The report labels them that way.
- The portal has most public cases since 2000. Older records are available from the State Bar Court on request, so the app can't reach them.
- If the portal has no case under the profile's number, the app tries the profile's other case numbers with the same digits. For example, a conviction case `23-C-30617` sits behind disbarment `23-O-30617`. Anything still not found is listed under "Gaps".
- Searching the portal by attorney name doesn't work yet; the app searches by the case numbers on the profile.
- Both sites are scraped HTML, not official APIs, so a redesign could break the parsers. `tests/` checks them against real saved pages; run `pytest` to see whether they still match.
- The app waits about a second between requests to the State Bar's servers. Keep it that way.

## Files

| File | What it does |
|---|---|
| `app/calbar.py` | Attorney search and profile parsing (apps.calbar.ca.gov) |
| `app/portal.py` | State Bar Court portal: search, docket, document download |
| `app/pipeline.py` | Ties it together: finds cases, filters and ranks filings, builds the report |
| `app/summarize.py` | Claude prompts and API calls |
| `app/main.py`, `app/static/index.html` | Web app |
| `app/cli.py` | Command line |
| `tests/` | Parser tests against real saved pages |
