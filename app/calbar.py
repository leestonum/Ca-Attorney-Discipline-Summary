"""Fetch attorney profiles and discipline documents from the State Bar of California.

The State Bar's public pages are not an API, so this module parses HTML
defensively: it looks for discipline tables by their headings and collects any
link that points at a court document, rather than relying on exact markup.
"""

from __future__ import annotations

import hashlib
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urljoin, urlparse

import httpx2 as httpx
from bs4 import BeautifulSoup, Tag

BASE = "https://apps.calbar.ca.gov"
PROFILE_URL = BASE + "/attorney/Licensee/Detail/{number}"
SEARCH_URL = BASE + "/attorney/LicenseeSearch/QuickSearch"

# Hosts we are willing to follow links to when hunting for documents.
DOC_HOSTS = ("calbar.ca.gov", "statebarcourt.ca.gov", "courts.ca.gov")

# State Bar Court case numbers look like 12-O-10001, 05-C-01234, 19-N-12345-YDR.
CASE_RE = re.compile(r"\b\d{2}-[A-Z]{1,2}-\d{4,5}(?:-[A-Z]{2,4})?\b")
# California Supreme Court discipline orders: S123456.
SUPREME_RE = re.compile(r"\bS\d{6}\b")

DOC_HINTS = ("courtdoc", "getdocument", "document", "discipline", "docket", "pdf")

CACHE_DIR = Path(__file__).resolve().parent.parent / ".cache"


@dataclass
class SearchResult:
    bar_number: str
    name: str
    status: str = ""
    city: str = ""
    admitted: str = ""


@dataclass
class DisciplineDoc:
    url: str
    label: str
    case_number: str = ""
    local_path: str = ""
    error: str = ""


@dataclass
class Profile:
    bar_number: str
    url: str
    name: str = ""
    status: str = ""
    # Each table: {"heading": str, "columns": [...], "rows": [[...], ...]}
    tables: list[dict] = field(default_factory=list)
    case_numbers: list[str] = field(default_factory=list)
    documents: list[DisciplineDoc] = field(default_factory=list)
    notices: list[str] = field(default_factory=list)


class CalBarClient:
    def __init__(self, delay: float = 1.0, timeout: float = 30.0):
        self.delay = delay
        self._last = 0.0
        self.http = httpx.Client(
            timeout=timeout,
            follow_redirects=True,
            headers={
                "User-Agent": "Mozilla/5.0 (compatible; discipline-lookup/1.0)",
                "Accept": "text/html,application/pdf;q=0.9,*/*;q=0.8",
            },
        )
        CACHE_DIR.mkdir(exist_ok=True)

    # -- HTTP -------------------------------------------------------------
    def _get(self, url: str, **kw) -> httpx.Response:
        wait = self.delay - (time.monotonic() - self._last)
        if wait > 0:
            time.sleep(wait)
        try:
            r = self.http.get(url, **kw)
        finally:
            self._last = time.monotonic()
        r.raise_for_status()
        return r

    # -- Search -------------------------------------------------------------
    def search(self, name: str) -> list[SearchResult]:
        r = self._get(SEARCH_URL, params={"FreeText": name})
        return parse_search(r.text)

    # -- Profile ------------------------------------------------------------
    def profile(self, bar_number: str, follow_depth: int = 1) -> Profile:
        bar_number = re.sub(r"\D", "", bar_number)
        url = PROFILE_URL.format(number=bar_number)
        r = self._get(url)
        prof = parse_profile(r.text, url, bar_number)

        # Some discipline links lead to a docket/case page rather than a PDF.
        # Follow those one level to find the actual documents.
        if follow_depth > 0:
            seen = {d.url for d in prof.documents}
            extra: list[DisciplineDoc] = []
            for d in list(prof.documents):
                if _looks_like_pdf_url(d.url):
                    continue
                try:
                    page = self._get(d.url)
                except httpx.HTTPError as e:
                    d.error = f"could not open: {e}"
                    continue
                if _is_pdf_response(page):
                    continue  # it was a PDF after all; keep it
                for sub in find_document_links(page.text, d.url):
                    if sub.url not in seen:
                        sub.case_number = sub.case_number or d.case_number
                        seen.add(sub.url)
                        extra.append(sub)
                d.error = "index page (documents listed separately)"
            prof.documents = [d for d in prof.documents if not d.error.startswith("index page")] + extra
        return prof

    # -- Documents ----------------------------------------------------------
    def download(self, doc: DisciplineDoc) -> DisciplineDoc:
        name = hashlib.sha1(doc.url.encode()).hexdigest()[:16] + ".pdf"
        path = CACHE_DIR / name
        if path.exists() and path.stat().st_size > 0:
            doc.local_path = str(path)
            return doc
        try:
            r = self._get(doc.url)
        except httpx.HTTPError as e:
            doc.error = f"download failed: {e}"
            return doc
        if not _is_pdf_response(r):
            doc.error = "link did not return a PDF"
            return doc
        path.write_bytes(r.content)
        doc.local_path = str(path)
        return doc


# ---------------------------------------------------------------------------
# Parsing (pure functions; tested against saved HTML)
# ---------------------------------------------------------------------------

def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


def _looks_like_pdf_url(url: str) -> bool:
    return urlparse(url).path.lower().endswith(".pdf")


def _is_pdf_response(r: httpx.Response) -> bool:
    return "pdf" in r.headers.get("content-type", "").lower() or r.content[:5] == b"%PDF-"


def _allowed_host(url: str) -> bool:
    host = urlparse(url).hostname or ""
    return any(host == h or host.endswith("." + h) for h in DOC_HOSTS)


def parse_search(html: str) -> list[SearchResult]:
    soup = BeautifulSoup(html, "html.parser")
    results: dict[str, SearchResult] = {}
    for a in soup.find_all("a", href=True):
        m = re.search(r"/Licensee/Detail/(\d+)", a["href"], re.I)
        if not m:
            continue
        num = m.group(1)
        if num in results:
            continue
        res = SearchResult(bar_number=num, name=_clean(a.get_text()))
        row = a.find_parent("tr")
        if row:
            cells = [_clean(td.get_text()) for td in row.find_all("td")]
            # Typical columns: Name | Status | Number | City | Admission Date
            for c in cells:
                if c == res.name or c == num:
                    continue
                if not res.status and re.fullmatch(r"[A-Za-z ,\-]+", c) and len(c) < 40 and any(
                    w in c.lower() for w in ("active", "inactive", "disbarred", "suspended", "resigned", "deceased", "not eligible")
                ):
                    res.status = c
                elif not res.admitted and re.fullmatch(r"\w+ \d{4}|\d{1,2}/\d{1,2}/\d{4}", c):
                    res.admitted = c
                elif not res.city and c and not c.isdigit():
                    res.city = c
        results[num] = res
    return list(results.values())


def _section(soup: BeautifulSoup, title: str) -> Tag | None:
    """The container for an <h3> section whose heading contains `title`."""
    for h in soup.find_all(["h3", "h4"]):
        if title.lower() in _clean(h.get_text()).lower():
            return h.parent
    return None


def _table_rows(table: Tag) -> tuple[list[str], list[list[str]]]:
    rows = table.find_all("tr")
    if not rows:
        return [], []
    columns = [_clean(c.get_text(" ")) for c in rows[0].find_all(["th", "td"])]
    body = [[_clean(c.get_text(" ")) for c in r.find_all(["td", "th"])] for r in rows[1:]]
    return columns, [r for r in body if any(r)]


def find_document_links(html: str | Tag, page_url: str) -> list[DisciplineDoc]:
    """Court-document links in a page or section. Prefers PDF over Word copies."""
    root = BeautifulSoup(html, "html.parser") if isinstance(html, str) else html
    docs: dict[str, DisciplineDoc] = {}
    for a in root.find_all("a", href=True):
        href = a["href"].strip()
        if href.startswith(("javascript:", "mailto:", "#")):
            continue
        url = urljoin(page_url, href)
        if not _allowed_host(url):
            continue
        low = url.lower()
        if "/licensee/detail/" in low or low.endswith((".doc", ".docx")):
            continue
        row = a.find_parent("tr")
        cells = [_clean(td.get_text(" ")) for td in row.find_all("td")] if row else []
        context = " ".join(cells) or _clean(a.get_text())
        case = CASE_RE.search(context) or CASE_RE.search(url) or SUPREME_RE.search(context)
        if not (_looks_like_pdf_url(url) or "courtdoc" in low or "getdocument" in low):
            continue
        # Label like "10/15/2015 — Decision" from the row (date, case, description).
        label = _clean(a.get_text())
        if len(cells) >= 3:
            desc = re.sub(r"\[(PDF|WORD)\]", "", cells[-1]).strip()
            label = f"{cells[0]} — {desc}" if desc else cells[0]
        docs.setdefault(url, DisciplineDoc(url=url, label=label, case_number=case.group(0) if case else ""))
    return list(docs.values())


def parse_profile(html: str, url: str, bar_number: str) -> Profile:
    soup = BeautifulSoup(html, "html.parser")
    prof = Profile(bar_number=bar_number, url=url)

    # Name: the profile header reads "Jane Q. Doe #123456".
    for h in soup.find_all(["h1", "h2", "h3"]):
        t = _clean(h.get_text(" "))
        if re.search(r"#\s*" + re.escape(bar_number) + r"\b", t):
            prof.name = _clean(re.sub(r"#\s*\d+", "", t))
            break
    if not prof.name and soup.title:
        prof.name = _clean(re.sub(r"#\s*\d+.*", "", soup.title.get_text()))

    # Status: <b>License Status: <span>Active</span></b>
    for b in soup.find_all(["b", "strong", "p", "div"]):
        t = _clean(b.get_text(" "))
        if t.startswith("License Status:") and len(t) < 80:
            prof.status = _clean(t.split(":", 1)[1])
            break

    sections = [
        ("License Status, Disciplinary and Administrative History", "History"),
        ("State Bar Court Cases", "State Bar Court Cases"),
    ]
    text_parts = []
    for title, heading in sections:
        sec = _section(soup, title)
        if not sec:
            continue
        for table in sec.find_all("table"):
            columns, body = _table_rows(table)
            if body:
                prof.tables.append({"heading": heading, "columns": columns, "rows": body})
                text_parts.append(" ".join(" ".join(r) for r in body))
        if heading == "State Bar Court Cases":
            prof.documents = find_document_links(sec, url)

    text = " ".join(text_parts)
    prof.case_numbers = sorted(set(CASE_RE.findall(text)) | set(SUPREME_RE.findall(text)))
    with_docs = {d.case_number for d in prof.documents}
    for c in prof.case_numbers:
        if c not in with_docs:
            prof.notices.append(f"No document posted on the profile for case {c}; it may be on the State Bar Court docket portal.")
    return prof
