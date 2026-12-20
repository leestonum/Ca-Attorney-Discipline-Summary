"""The end-to-end lookup: profile -> documents -> summaries -> report."""

from __future__ import annotations

import hashlib
import re
from dataclasses import asdict
from typing import Callable

from .calbar import CACHE_DIR, CalBarClient, DisciplineDoc, Profile
from .portal import PortalClient, portal_query
from .summarize import summarize_document, summarize_overall

Progress = Callable[[str], None]

# Filings with no substance: skip them so we don't pay to summarize paperwork.
PROCEDURAL = re.compile(
    r"cert(ificate)?\.? of (electronic )?service|^cos\b|proof of service|notice of assignment|"
    r"cost certificate|notice of (hearing|status conference|appearance)|substitution of attorney|"
    r"scheduling order|status conference order|order (re|setting) (status|hearing)|"
    r"filing fee|transmittal of record|compliance declaration",
    re.I,
)
# Most informative first, so a per-case cap keeps the documents that matter.
PRIORITY = [
    r"supreme court order", r"decision", r"opinion", r"stipulat", r"recommendation", r"disbar",
    r"notice of disciplinary charges|conviction transmittal|initiating", r"order", r"motion", r"9\.20",
]


def _rank(name: str) -> int:
    for i, pat in enumerate(PRIORITY):
        if re.search(pat, name, re.I):
            return i
    return len(PRIORITY)


def _core(case_number: str) -> str:
    """'SBC-23-O-30617' -> '23-30617' (year and serial; the letter varies)."""
    m = re.search(r"(\d{2})-[A-Z]{1,2}-(\d{4,5})", case_number)
    return f"{m.group(1)}-{m.group(2)}" if m else case_number


def collect_portal_docs(prof: Profile, portal: PortalClient, progress: Progress,
                        max_docs_per_case: int) -> tuple[list[DisciplineDoc], set[str], list[dict]]:
    """Find each profile case on the State Bar Court portal. Returns docs, cases covered, case info."""
    docs: list[DisciplineDoc] = []
    covered: set[str] = set()
    cases_info: list[dict] = []
    seen_eids: set[str] = set()

    by_core: dict[str, list[str]] = {}
    for cn in prof.case_numbers:
        by_core.setdefault(_core(cn), []).append(cn)

    for core, numbers in by_core.items():
        found = []
        for cn in numbers:  # try each letter variant the profile lists
            progress(f"Searching the State Bar Court portal for {portal_query(cn)}")
            try:
                found = portal.search(portal_query(cn))
            except Exception as e:
                progress(f"Portal search failed for {cn}: {e}")
                found = []
            if found:
                break
        for case in found:
            if case.detail_url in seen_eids:
                continue
            seen_eids.add(case.detail_url)
            try:
                portal.case(case)
            except Exception as e:
                progress(f"Could not open portal case {case.case_number}: {e}")
                continue
            covered.update(numbers)
            substantive = [d for d in case.documents if not PROCEDURAL.search(d.name)]
            substantive.sort(key=lambda d: _rank(d.name))
            skipped = len(case.documents) - len(substantive)
            chosen = substantive[:max_docs_per_case]
            cases_info.append({
                "case_number": case.case_number, "type": case.case_type, "status": case.status,
                "file_date": case.file_date, "judge": case.judge,
                "documents_on_docket": [d.name for d in case.documents],
                "procedural_skipped": skipped, "not_reviewed_over_cap": [d.name for d in substantive[max_docs_per_case:]],
            })
            progress(f"{case.case_number}: {len(case.documents)} filing(s) on the docket, "
                     f"{len(chosen)} to review ({skipped} procedural skipped)")
            for d in chosen:
                docs.append(_fetch_portal_doc(portal, d, case.case_number, progress))
    return docs, covered, cases_info


def _fetch_portal_doc(portal: PortalClient, d, case_number: str, progress: Progress) -> DisciplineDoc:
    key = re.search(r"eid=([0-9A-Fa-f]+)", d.viewer_url)
    path = CACHE_DIR / f"portal-{(key.group(1) if key else hashlib.sha1(d.viewer_url.encode()).hexdigest())[:20]}.pdf"
    doc = DisciplineDoc(url=d.viewer_url, label=d.name, case_number=case_number)
    if path.exists() and path.stat().st_size:
        doc.local_path = str(path)
        return doc
    progress(f"Downloading {case_number}: {d.name}")
    try:
        data, _ = portal.download(d)
        path.write_bytes(data)
        doc.local_path = str(path)
    except Exception as e:
        doc.error = f"download failed: {e}"
    return doc


def run_report(bar_number: str, progress: Progress = print, client: CalBarClient | None = None,
               portal: PortalClient | None = None, max_docs_per_case: int = 12) -> dict:
    client = client or CalBarClient()
    portal = portal or PortalClient()
    progress(f"Loading State Bar profile #{bar_number}")
    prof: Profile = client.profile(bar_number)
    progress(f"Found {prof.name or 'attorney'} (status: {prof.status or 'unknown'}); "
             f"{len(prof.case_numbers)} discipline case number(s), {len(prof.documents)} document(s) linked on the profile")

    documents: list[DisciplineDoc] = []
    portal_cases: list[dict] = []
    covered: set[str] = set()
    if prof.case_numbers:
        documents, covered, portal_cases = collect_portal_docs(prof, portal, progress, max_docs_per_case)

    # Profile-linked PDFs are older copies of the same filings. Use them only for
    # cases the portal didn't have.
    for d in prof.documents:
        if d.case_number and d.case_number in covered:
            continue
        progress(f"Downloading from profile: {d.label}")
        documents.append(client.download(d))

    out_docs = []
    for i, doc in enumerate(documents, 1):
        summary = ""
        if not doc.error:
            progress(f"Reading and summarizing {i}/{len(documents)}: {doc.case_number} {doc.label}")
            try:
                summary = summarize_document(doc.local_path, doc.label, doc.case_number)
            except Exception as e:  # one bad document shouldn't sink the report
                doc.error = f"summary failed: {e}"
        out_docs.append({**asdict(doc), "summary": summary})

    profile_dict = asdict(prof)
    profile_dict["notices"] = [f"Case {c} was not found on the State Bar Court portal and has no document on the profile."
                               for c in prof.case_numbers
                               if c not in covered and not any(d.case_number == c for d in prof.documents)]
    profile_dict["portal_cases"] = portal_cases

    if not (prof.case_numbers or out_docs):
        report = (f"## Bottom line\nThe State Bar profile for {prof.name or '#' + bar_number} "
                  f"(status: {prof.status or 'unknown'}) shows no public discipline cases. "
                  f"Confirm on the profile: {prof.url}")
    else:
        progress("Writing the overall report")
        report = summarize_overall(
            profile_dict,
            [{"label": d["label"], "case_number": d["case_number"], "error": d["error"], "summary": d["summary"]}
             for d in out_docs],
        )
    progress("Done")
    return {"profile": profile_dict, "documents": out_docs, "report": report}


def normalize_query(q: str) -> tuple[str, str]:
    """Return ("number", digits) or ("name", text)."""
    q = q.strip()
    digits = re.sub(r"[\s#]", "", q)
    if digits.isdigit():
        return "number", digits
    return "name", q
