"""Fetch documents from the State Bar Court case portal (discipline.calbar.ca.gov).

Most discipline documents, and all documents for cases from 2019 on, are
filed here rather than linked from the attorney profile. The portal is a
Tyler Odyssey site. It works over plain HTTP if you go through the same steps
a browser does, in one cookie session:

  1. load the search page             -> session cookie
  2. POST the Smart Search form       -> search stored in the session
  3. GET the results grid             -> CaseDetail?eid=... links
  4. GET each case page               -> "View Document" links plus the case keys
                                         that the page's JavaScript appends to them
  5. GET the viewer page              -> a DownloadDocumentFile link
  6. GET that link                    -> the PDF
"""

from __future__ import annotations

import html as htmlmod
import re
import time
from dataclasses import dataclass, field
from urllib.parse import urlencode

import httpx2 as httpx
from bs4 import BeautifulSoup

ROOT = "https://discipline.calbar.ca.gov"
PORTAL = ROOT + "/portal"


@dataclass
class PortalDoc:
    name: str
    doc_type: str
    viewer_url: str


@dataclass
class PortalCase:
    case_number: str
    detail_url: str
    style: str = ""
    file_date: str = ""
    case_type: str = ""
    status: str = ""
    judge: str = ""
    documents: list[PortalDoc] = field(default_factory=list)


def portal_query(case_number: str) -> str:
    """Cases numbered 19-... or later are filed under an SBC- prefix."""
    cn = case_number.upper().removeprefix("SBC-").removeprefix("SBC ").strip()
    m = re.match(r"(\d{2})-", cn)
    if m and 19 <= int(m.group(1)) <= 89:
        return "SBC-" + cn
    return cn


class PortalClient:
    def __init__(self, delay: float = 1.0, timeout: float = 90.0):
        self.delay = delay
        self._last = 0.0
        self.http = httpx.Client(timeout=timeout, follow_redirects=True,
                                 headers={"User-Agent": "Mozilla/5.0 (compatible; discipline-lookup/1.0)"})
        self._started = False

    def _req(self, method: str, url: str, **kw) -> httpx.Response:
        wait = self.delay - (time.monotonic() - self._last)
        if wait > 0:
            time.sleep(wait)
        try:
            r = self.http.request(method, url, **kw)
        finally:
            self._last = time.monotonic()
        r.raise_for_status()
        return r

    def search(self, query: str) -> list[PortalCase]:
        if not self._started:
            self._req("GET", PORTAL + "/Home/Dashboard/29")
            self._started = True
        self._req("POST", PORTAL + "/SmartSearch/SmartSearch/SmartSearch", data={
            "Settings.CaptchaEnabled": "False",
            "caseCriteria.SearchCriteria": query,
            "caseCriteria.SearchCases": "true",
            "caseCriteria.SearchBy": "SmartSearch",
            "caseCriteria.CourtLocation": "All Locations",
        })
        r = self._req("GET", PORTAL + "/SmartSearch/SmartSearchResults")
        return parse_results(r.text)

    def case(self, c: PortalCase) -> PortalCase:
        r = self._req("GET", c.detail_url)
        return parse_case(r.text, c)

    def download(self, doc: PortalDoc) -> tuple[bytes, str]:
        """Return (pdf_bytes, filename)."""
        viewer = self._req("GET", doc.viewer_url).text
        m = re.search(r'href="(/portal/DocumentViewer/DownloadDocumentFile/Download\?[^"]+)"', viewer)
        if not m:
            raise ValueError("no download link on the document viewer page")
        r = self._req("GET", ROOT + htmlmod.unescape(m.group(1)))
        if r.content[:5] != b"%PDF-" and "pdf" not in r.headers.get("content-type", ""):
            raise ValueError("portal did not return a PDF")
        fname = ""
        cd = r.headers.get("content-disposition", "")
        fm = re.search(r'filename="?([^";]+)', cd)
        if fm:
            fname = fm.group(1)
        return r.content, fname


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


def parse_results(html: str) -> list[PortalCase]:
    soup = BeautifulSoup(html, "html.parser")
    out: dict[str, PortalCase] = {}
    for a in soup.select("a.caseLink"):
        eid = a.get("data-caseid", "")
        if not eid:
            m = re.search(r"CaseDetail\?eid=([0-9A-Fa-f]+)", a.get("data-url", "") + a.get("href", ""))
            eid = m.group(1) if m else ""
        if not eid:
            continue
        url = f"{PORTAL}/Case/CaseDetail?eid={eid}"
        row = a.find_parent("tr")
        cells = [_clean(td.get_text(" ")) for td in row.find_all("td")] if row else []
        # Columns: Case Number | Style / Defendant | File Date | Type | Status | ...
        c = PortalCase(case_number=_clean(a.get_text()), detail_url=url)
        if len(cells) >= 5:
            c.style, c.file_date, c.case_type, c.status = cells[1], cells[2].replace(" 12:00:00 AM", ""), cells[3], cells[4]
        out.setdefault(url, c)
    return list(out.values())


def parse_case(html: str, c: PortalCase) -> PortalCase:
    def js(key: str) -> str:
        m = re.search(key + r':\s*"([^"]*)"', html)
        return m.group(1) if m else ""

    keys = {"caseNum": js("caseNum"), "locationId": js("locationId"), "caseId": js("caseId")}
    soup = BeautifulSoup(html, "html.parser")

    text = _clean(soup.get_text(" "))
    jm = re.search(r"Judicial Officer\s+(.+?)\s+File Date", text)
    if jm:
        c.judge = jm.group(1)

    docs: dict[str, PortalDoc] = {}
    for a in soup.select("a.document-download"):
        href = htmlmod.unescape(a.get("href", ""))
        m = re.search(r"eid=([0-9A-Fa-f]+)&docTypeId=(\d+)", href)
        if not m:
            continue
        params = {"eid": m.group(1), "docTypeId": m.group(2), **{k: v for k, v in keys.items() if v}}
        if a.get("data-doc-doctype"):
            params["docType"] = a["data-doc-doctype"]
        if a.get("data-doc-docname"):
            params["docName"] = a["data-doc-docname"]
        ev = a.find_parent(class_="portal-case-event")
        if ev and ev.get("data-event-description"):
            params["eventName"] = ev["data-event-description"]
        url = PORTAL + "/DocumentViewer/Display?" + urlencode(params)
        docs.setdefault(m.group(1), PortalDoc(name=a.get("data-doc-docname", "") or "Document",
                                              doc_type=a.get("data-doc-doctype", ""), viewer_url=url))
    c.documents = list(docs.values())
    return c
