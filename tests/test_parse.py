"""Parsers tested against real pages saved from the State Bar sites (Dec 2026)."""
from pathlib import Path

from app.calbar import parse_profile, parse_search
from app.pipeline import PROCEDURAL, _core
from app.portal import PortalCase, parse_case, parse_results, portal_query

F = Path(__file__).parent / "fixtures"


def test_profile():
    p = parse_profile((F / "profile_277257.html").read_text(), "https://apps.calbar.ca.gov/attorney/Licensee/Detail/277257", "277257")
    assert p.name == "Andrea J Smith"
    assert p.status == "Disbarred"
    assert p.case_numbers == ["13-O-16074"]
    assert [d.url for d in p.documents] == [
        "https://apps.calbar.ca.gov/courtDocs/13-O-16074-2.pdf",
        "https://apps.calbar.ca.gov/courtDocs/13-O-16074-1.pdf",
    ]
    assert p.documents[0].label == "10/15/2015 — Decision"
    assert [t["heading"] for t in p.tables] == ["History", "State Bar Court Cases"]


def test_search():
    r = parse_search((F / "search_smith.html").read_text())
    assert len(r) > 400
    andrea = next(x for x in r if x.bar_number == "277257")
    assert andrea.status == "Disbarred" and andrea.name.startswith("Smith, Andrea")


def test_portal_results():
    cases = parse_results((F / "portal_results_SBC-25-O-30981.html").read_text())
    assert len(cases) == 1
    c = cases[0]
    assert c.case_number == "SBC-25-O-30981" and c.file_date == "11/13/2025"
    assert c.detail_url.startswith("https://discipline.calbar.ca.gov/portal/Case/CaseDetail?eid=")


def test_portal_case():
    c = parse_case((F / "portal_case_13-O-16074.html").read_text(), PortalCase("13-O-16074", "x"))
    assert [d.name for d in c.documents] == ["Supreme Court Order", "Decision and Order of Involuntary Inactive Enrollment", "Notice of Disciplinary Charges"]
    u = c.documents[0].viewer_url
    assert "caseNum=13-O-16074" in u and "locationId=1100" in u and "caseId=" in u and "docName=Supreme+Court+Order" in u
    assert c.judge == "Miles, Donald F"


def test_helpers():
    assert portal_query("13-O-16074") == "13-O-16074"
    assert portal_query("23-C-30617") == "SBC-23-C-30617"
    assert portal_query("SBC-25-O-30981") == "SBC-25-O-30981"
    assert _core("SBC-23-O-30617") == _core("23-C-30617")
    assert PROCEDURAL.search("Certificate of Electronic Service")
    assert PROCEDURAL.search("cert of service")
    assert not PROCEDURAL.search("Supreme Court Order - Final Discipline")
    assert not PROCEDURAL.search("Notice of Disciplinary Charges")
