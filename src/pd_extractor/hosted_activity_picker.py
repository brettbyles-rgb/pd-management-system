"""Durable accountability-picker requests in the development run/call store."""
import json
from contextlib import closing

from fastapi import HTTPException

from .development_store import now
from .onet_review_api import cloud_connector


def cached_result(request, key, compute):
    if not (getattr(request.state, "admin_actor", None) or getattr(request.state, "onet_reviewer", None)):
        raise HTTPException(401, "Sign in to use development suggestions.")
    run_id = "picker:" + key
    with closing(cloud_connector()) as connection:
        connection.execute(
            "INSERT INTO development_runs(id,payload,created_at) VALUES(?,?,?) ON CONFLICT(id) DO NOTHING",
            (run_id, '{"kind":"accountability-picker"}', now()),
        )
        claim = connection.execute(
            "INSERT INTO development_calls(run_id,step,status,payload) VALUES(?,0,'running','{}') "
            "ON CONFLICT(run_id,step) DO NOTHING RETURNING step", (run_id,)
        ).fetchone()
        if not claim:
            saved = connection.execute(
                "SELECT status,payload FROM development_calls WHERE run_id=? AND step=0", (run_id,)
            ).fetchone()
            if saved["status"] == "complete":
                return json.loads(saved["payload"])
            if saved["status"] == "running":
                raise HTTPException(409, "These suggestions are being prepared. Reopen this page shortly.")
            raise HTTPException(503, "This suggestion request needs administrator review.")
        connection.commit()
    try:
        value = compute()
        payload = json.dumps(value)
    except Exception:
        with closing(cloud_connector()) as connection:
            connection.execute("UPDATE development_calls SET status='failed' WHERE run_id=? AND step=0", (run_id,))
            connection.commit()
        raise
    with closing(cloud_connector()) as connection:
        connection.execute("UPDATE development_calls SET status='complete',payload=? WHERE run_id=? AND step=0",
                           (payload, run_id))
        connection.commit()
    return value
