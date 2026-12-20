"""Read discipline documents with Claude and write plain-English summaries."""

from __future__ import annotations

import base64
import json
from pathlib import Path

import anthropic

MODEL = "claude-opus-5-5"
# Claude reads PDFs directly (including scanned ones) up to these limits.
MAX_PDF_BYTES = 30 * 1024 * 1024
MAX_PDF_PAGES = 600

DOC_SYSTEM = """You review California State Bar discipline records for a reader who wants to understand what an attorney did and what happened as a result.

Write accurately and neutrally. Rules:
- Report only what the document says. Never guess or fill gaps.
- Keep allegations (a Notice of Disciplinary Charges, a complaint) separate from findings, admissions and stipulated facts. Say which each statement is.
- Give the page number for every key fact, as (p. N).
- If the document is procedural only (a notice of hearing, a docket entry), say so in one line and stop.

Use this structure in Markdown:
### Document
Type of document, court (State Bar Court / California Supreme Court), case number(s), date, judge if named.
### What happened
The underlying conduct, client matters and dates, in short paragraphs or bullets.
### Rules violated
Each Business and Professions Code section or Rule of Professional Conduct charged or found, and whether it was charged, admitted, found or dismissed.
### Outcome
The discipline recommended or imposed (disbarment, actual suspension, stayed suspension, probation, reproval), its length, conditions (restitution amounts and payees, MPRE, Rule 9.20, reporting), and the effective date.
### Aggravating and mitigating factors
### Prior discipline
Anything the document says about earlier cases.
### Plain-English summary
Three to five sentences a non-lawyer would understand."""

OVERALL_SYSTEM = """You write the final report on an attorney's California State Bar discipline history, from the State Bar profile data and per-document summaries you are given.

Be accurate and neutral. Use only what is in the material. Where documents conflict or something is missing (for example a case listed on the profile with no document found), say so.

Markdown structure:
## Bottom line
Two to four sentences: current license status, how many disciplinary matters, the most serious outcome.
## Timeline
A table: Date | Case number | Event | Outcome.
## Each matter
One subsection per case: the conduct, the violations found, the discipline, and conditions such as restitution.
## Patterns and red flags
Recurring kinds of misconduct (client trust account problems, abandonment, failure to communicate, moral turpitude, criminal convictions, failure to comply with probation), if any. If none, say so.
## Gaps
Cases or actions on the profile for which no document was reviewed, and substantive filings listed on a docket that were not reviewed (see portal_cases). Procedural filings that were skipped need no mention.

End with: "Source: State Bar of California public records. Summaries are machine-generated; read the original documents before relying on them." """


def _client() -> anthropic.Anthropic:
    return anthropic.Anthropic()


def _pdf_page_count(path: Path) -> int:
    try:
        from pypdf import PdfReader

        return len(PdfReader(str(path)).pages)
    except Exception:
        return 0


def _pdf_text(path: Path) -> str:
    import pdfplumber

    parts = []
    with pdfplumber.open(str(path)) as pdf:
        for i, page in enumerate(pdf.pages, 1):
            parts.append(f"\n--- page {i} ---\n{page.extract_text() or ''}")
    return "".join(parts)


def _call(system: str, content: list[dict]) -> str:
    """One streamed request, with server-side fallback if the model declines."""
    client = _client()
    with client.beta.messages.stream(
        model=MODEL,
        max_tokens=32000,
        system=system,
        thinking={"type": "adaptive"},
        output_config={"effort": "high"},
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        messages=[{"role": "user", "content": content}],
    ) as stream:
        msg = stream.get_final_message()

    if msg.stop_reason == "refusal":
        return "_Claude declined to summarize this document._"
    text = "".join(b.text for b in msg.content if b.type == "text").strip()
    if msg.stop_reason == "max_tokens":
        text += "\n\n_(Summary was cut off at the length limit.)_"
    return text


def summarize_document(path: str | Path, label: str = "", case_number: str = "") -> str:
    path = Path(path)
    intro = f"Summarize this State Bar discipline document. Link text on the State Bar site: {label or 'n/a'}. Case number: {case_number or 'unknown'}."
    size = path.stat().st_size
    pages = _pdf_page_count(path)

    if size <= MAX_PDF_BYTES and (pages == 0 or pages <= MAX_PDF_PAGES):
        data = base64.standard_b64encode(path.read_bytes()).decode()
        content = [
            {"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": data}},
            {"type": "text", "text": intro},
        ]
        return _call(DOC_SYSTEM, content)

    # Too big to send as a PDF: fall back to extracted text, which Claude's 1M
    # context comfortably holds. Scanned pages without a text layer are lost here.
    text = _pdf_text(path)
    content = [{"type": "text", "text": f"{intro}\n\nThe PDF was too large to attach; its extracted text follows.\n<document>\n{text}\n</document>"}]
    return _call(DOC_SYSTEM, content)


def summarize_overall(profile: dict, doc_summaries: list[dict]) -> str:
    payload = {
        "profile": {k: profile.get(k) for k in ("name", "bar_number", "status", "url", "tables", "case_numbers", "notices", "portal_cases")},
        "documents": doc_summaries,
    }
    content = [{"type": "text", "text": "Write the discipline report from this material.\n\n" + json.dumps(payload, indent=2)}]
    return _call(OVERALL_SYSTEM, content)
