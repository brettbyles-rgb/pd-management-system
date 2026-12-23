"""Read-only checks for a running local Explorer preview. Run with Python 3.11+."""
import json
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = "http://127.0.0.1:8769"


def get(path, body=None):
    request = Request(ROOT+path, data=json.dumps(body).encode() if body else None,
                      headers={"Content-Type": "application/json"})
    with urlopen(request, timeout=20) as response:
        return response.read()


def main():
    page = get("/career-explorer").decode()
    payload, _ = json.JSONDecoder().raw_decode(page.split("const DATA = ", 1)[1])
    roles = payload["roles"]
    assert len(payload["caps"]) == 20
    assert all(r["preview_document"] for r in roles)
    reviewed = [r for r in roles if r.get("published_version")]
    assert reviewed and all(k in payload["labels"] for r in reviewed for k in r["published_items"])
    for title in ("Student Administration Officer", "Payroll Officer", "Project Coordinator"):
        start = next(r for r in roles if r["t"] == title)
        options = json.loads(get("/api/career-explorer/candidates?role_id="+start["id"]))["candidates"]
        assert options and all(o["grade_delta"] >= 0 and roles[o["i"]]["id"] == o["id"] for o in options)
        assert len({o["id"] for o in options}) == len(options)
        path = "/role-description/"+options[0]["id"]
        assert b"Download original Word document" in get(path)
        assert get(path+"?download=true").startswith(b"PK")
    assert b"Choose your development activities" in get("/activity-picker")
    for cap in payload["caps"]:
        body = dict(role_id=start["id"], capability=cap, level="Adept")
        result = json.loads(get("/api/activity-picker/prepare", body))
        assert result["example"] and len(result["cards"]) == 12
        assert all(c["indicator"] and c["action"] and c["evidence"] for c in result["cards"])
    for path in ("/role-description/unknown", "/validation", "/admin"):
        try:
            get(path)
        except HTTPError as exc:
            assert exc.code == 404
        else:
            raise AssertionError(path)
    print(f"Passed for {len(roles)} roles, {len(reviewed)} reviews and 20 capability card sets.")


if __name__ == "__main__":
    main()
