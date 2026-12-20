"""Web app: search an attorney, then build a discipline report in the background."""

from __future__ import annotations

import tempfile
import threading
import uuid
from dataclasses import asdict
from pathlib import Path

from fastapi import FastAPI, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

from .calbar import CalBarClient
from .pipeline import normalize_query, run_report
from .summarize import summarize_document, summarize_overall

app = FastAPI(title="CA State Bar Discipline Lookup")
STATIC = Path(__file__).parent / "static"
JOBS: dict[str, dict] = {}


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/search")
def search(q: str):
    kind, value = normalize_query(q)
    if kind == "number":
        return {"kind": "number", "results": [{"bar_number": value, "name": f"Bar #{value}"}]}
    try:
        results = CalBarClient().search(value)
    except Exception as e:
        raise HTTPException(502, f"State Bar search failed: {e}")
    return {"kind": "name", "results": [asdict(r) for r in results]}


class ReportRequest(BaseModel):
    bar_number: str


def _start(target, *args) -> str:
    job_id = uuid.uuid4().hex[:12]
    job = {"status": "running", "log": [], "result": None, "error": None}
    JOBS[job_id] = job

    def work():
        try:
            job["result"] = target(*args, progress=job["log"].append)
            job["status"] = "done"
        except Exception as e:
            job["error"] = str(e)
            job["status"] = "error"

    threading.Thread(target=work, daemon=True).start()
    return job_id


@app.post("/api/report")
def start_report(req: ReportRequest):
    return {"job_id": _start(run_report, req.bar_number)}


@app.post("/api/upload")
async def upload(files: list[UploadFile]):
    """Fallback: summarize PDFs the user downloaded themselves."""
    tmp = Path(tempfile.mkdtemp(prefix="upload-"))
    saved = []
    for f in files:
        p = tmp / Path(f.filename or "doc.pdf").name
        p.write_bytes(await f.read())
        saved.append(p)

    def run(paths, progress):
        docs = []
        for i, p in enumerate(paths, 1):
            progress(f"Reading and summarizing {p.name} ({i}/{len(paths)})")
            docs.append({"label": p.name, "case_number": "", "url": "", "error": "", "summary": summarize_document(p, p.name)})
        progress("Writing the overall report")
        report = summarize_overall({"name": "", "bar_number": "", "status": "", "url": "", "tables": [],
                                    "case_numbers": [], "notices": []}, docs)
        progress("Done")
        return {"profile": None, "documents": docs, "report": report}

    return {"job_id": _start(run, saved)}


@app.get("/api/jobs/{job_id}")
def job_status(job_id: str):
    job = JOBS.get(job_id)
    if not job:
        raise HTTPException(404, "No such job")
    return job
