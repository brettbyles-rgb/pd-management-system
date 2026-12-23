"""Loopback-only Explorer preview. No administration routes or provider calls."""
import argparse
from contextlib import closing
from html import escape
import json
from pathlib import Path
import sqlite3

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .activity_admin import published
from .career_explorer_reference_data import build_reference_payloads
from .career_explorer_ui import render_career_explorer
from .matrix_suggestions import matrix_ratings, rank_matrix_roles

HERE = Path(__file__).parent


def load_reviews(snapshot, db, payload):
    """Replay only verified PDs through the normal last-completed review reader."""
    tables = json.loads(snapshot.read_text(encoding="utf-8-sig"))["tables"]
    local = {r["id"]: r for r in db.execute(
        "SELECT id, position_description_no, role_title, source_filename FROM position_descriptions")}
    valid = []
    for row in tables["work_item_reviews"]:
        pd = local.get(row["pd_id"])
        source = json.loads(row["source_json"])
        if not pd or source["title"].strip().casefold() != pd["role_title"].strip().casefold():
            continue
        number = source.get("pd_number")
        if number and number not in (pd["position_description_no"], pd["source_filename"].split()[0]):
            continue
        valid.append(row)
    with closing(sqlite3.connect(":memory:")) as scratch:
        scratch.row_factory = sqlite3.Row
        for name, cols in {
            "work_item_catalogues": "version,catalogue_json",
            "work_item_catalogue_events": "version,revision,payload_json",
            "work_item_reviews": "review_id,pd_id,version",
            "work_item_events": "review_id,created_at,revision,request_id,payload_json,result_json",
        }.items():
            rows = valid if name == "work_item_reviews" else tables[name]
            scratch.execute(f"CREATE TABLE {name} ({cols})")
            marks = ",".join("?" for _ in cols.split(","))
            scratch.executemany(f"INSERT INTO {name} VALUES ({marks})",
                                ([row[k] for k in cols.split(",")] for row in rows))
        published(scratch, payload)


# Illustrative activities for exercising the picker without an external model.
EXAMPLES = [
    ("Explain a difficult decision", "Explain the trade-offs behind a decision to someone affected by it.", "A short decision note and their feedback"),
    ("Test a simpler approach", "Trial one change to a recurring task and check whether it saves effort.", "Before and after timings"),
    ("Clarify a handover", "Ask a colleague to follow your handover and fix the steps they find unclear.", "A revised handover and feedback"),
    ("Compare two options", "Compare two ways to resolve a problem and recommend one within your authority.", "A comparison and recommendation"),
    ("Respond to a setback", "Review an unexpected delay with a colleague and agree on one way to prevent a repeat.", "An agreed action and a follow-up note"),
    ("Check who benefits", "Ask a person who uses your work what would make it more useful and test their suggestion.", "Feedback and a revised example"),
    ("Spot a recurring risk", "Trace a recurring error to its source and propose a practical check.", "A risk note and a test result"),
    ("Resolve competing priorities", "Agree on a sequence for two competing requests and explain the effect on delivery.", "A revised schedule"),
    ("Bring another perspective in", "Ask a colleague to challenge an assumption before you finalise a recommendation.", "The assumption and what changed"),
    ("Improve a team resource", "Test a shared guide with someone new to the task and revise it using their questions.", "An updated guide"),
    ("Make progress visible", "Choose a simple measure of progress and share what it reveals about a current task.", "A short progress update"),
    ("Review an outcome", "Compare an outcome with the original request and identify what to do differently next time.", "A short retrospective"),
]


def create_preview(database, reviews, documents):
    with closing(sqlite3.connect(database.resolve().as_uri()+"?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        routes, payload = build_reference_payloads(db, eligible_codes=matrix_ratings(), include_filenames=True)
        load_reviews(reviews, db, payload)
    roles = payload["roles"]
    by_id = {r["id"]: r for r in roles}
    paths = {}
    folders = [documents.resolve(), (database.parent/"uploaded-pds").resolve()]
    for role in roles:
        name = role.pop("filename")
        for folder in folders:
            path = folder / name
            if path.suffix.lower() == ".docx" and path.is_file() and path.resolve().parent == folder:
                paths[role["id"]] = path
                role["preview_document"] = True
                break
    print(f'{len(roles)} roles, {len(paths)} documents, '
          f'{sum(bool(r.get("published_version")) for r in roles)} reviewed roles', flush=True)
    indicators = json.loads((HERE/"development_reference.json").read_text(encoding="utf8"))["indicators"]
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])
    app.mount("/assets", StaticFiles(directory=HERE/"static"))

    @app.get("/career-explorer", response_class=HTMLResponse)
    def explorer():
        return render_career_explorer(routes, payload)

    @app.get("/api/career-explorer/candidates")
    def candidates(role_id: str, allow_down: bool = False):
        if role_id not in by_id:
            raise HTTPException(404)
        return rank_matrix_roles(roles, role_id, matrix_ratings(), allow_down=allow_down)

    @app.get("/activity-picker", response_class=HTMLResponse)
    def activities():
        return (HERE/"templates/development_picker.html").read_text(encoding="utf8")

    @app.post("/api/activity-picker/prepare")
    def prepare(body: dict):
        role = by_id.get(body.get("role_id"))
        rows = indicators.get(f"{body.get('capability')}|{body.get('level')}")
        if not role or not rows:
            raise HTTPException(422, "Choose a role and a valid capability level.")
        cards = []
        for index, (title, action, evidence) in enumerate(EXAMPLES):
            row = rows[index % len(rows)]
            cards.append(dict(slot=index+1, title=title, action=action, evidence=evidence,
                              indicator=row["text"], indicator_id=row["id"]))
        return dict(role=role["t"], cards=cards, status="example", example=True)

    @app.get("/role-description/{role_id}", response_class=HTMLResponse)
    def description(role_id: str, download: bool = False):
        from docx import Document
        from docx.text.paragraph import Paragraph
        if role_id not in paths:
            raise HTTPException(404)
        path = paths[role_id]
        if download:
            return FileResponse(path, filename=path.name)
        title = escape(by_id[role_id]["t"])
        def blocks(container):
            result = []
            for block in container.iter_inner_content():
                if isinstance(block, Paragraph):
                    tag = "h2" if block.style.name.startswith("Heading") else "p"
                    if block.text.strip():
                        result.append(f"<{tag}>{escape(block.text)}</{tag}>")
                else:
                    table = []
                    for row in block.rows:
                        cells = []
                        last = None
                        for cell in row.cells:
                            if cell._tc is not last:
                                cells.append("<td>"+blocks(cell)+"</td>")
                                last = cell._tc
                        table.append("<tr>"+"".join(cells)+"</tr>")
                    result.append("<table>"+"".join(table)+"</table>")
            return "".join(result)
        return f"""<!doctype html><html lang="en-AU"><meta charset="utf-8">
        <meta name="viewport" content="width=device-width,initial-scale=1">
        <title>{title}</title><link rel="stylesheet" href="/assets/cpe.css">
        <style>body{{max-width:900px;margin:auto;padding:24px;color:#22272b;line-height:1.5}}
        table{{border-collapse:collapse;width:100%;table-layout:fixed}}
        td{{border:1px solid #dcd6cd;vertical-align:top;padding:10px;overflow-wrap:anywhere}}
        p{{white-space:pre-line;margin:8px 0}}a{{color:#155f68}}h2{{font-size:1.2rem}}</style>
        <main><h1>{title}</h1><a href="?download=true">Download original Word document</a>
        {blocks(Document(path))}</main></html>"""
    return app


if __name__ == "__main__":
    import uvicorn
    parser = argparse.ArgumentParser()
    for arg in ("database", "reviews", "documents"):
        parser.add_argument("--"+arg, type=Path, required=True)
    parser.add_argument("--port", type=int, default=8769)
    args = parser.parse_args()
    uvicorn.run(create_preview(args.database, args.reviews, args.documents),
                host="127.0.0.1", port=args.port)
