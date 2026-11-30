"""FastAPI upgrade guard (2026-11-29, Data Security Checklist B8).

Newer FastAPI keeps included routers nested, so code that looped over
app.routes stopped seeing real routes — the Permission Matrix guard would have
silently matched nothing and let every write through. These tests make sure,
on whatever FastAPI is installed:
  - every route in auth/route_actions.py is found by the guard's matcher, and
  - empty text form fields still reach routes as "" (utils/fastapi_compat).
"""
import pathlib
import re
import sys

ROOT = str(pathlib.Path(__file__).resolve().parent.parent)
sys.path.insert(0, ROOT)

_UUID = "3fa85f64-5717-4562-b3fc-2c963f66afa6"


def test_guard_matches_every_mapped_route():
    from starlette.requests import Request
    from main import app
    from auth.action_guard import _match_route
    from auth.route_actions import ROUTE_ACTIONS

    missed = []
    for method, path in ROUTE_ACTIONS:
        found = None
        for fill in (_UUID, "1"):
            sample = re.sub(r"\{[^}:]+:path\}", "a/b", path)
            sample = re.sub(r"\{[^}]+\}", fill, sample)
            scope = {"type": "http", "method": method, "path": sample, "root_path": "",
                     "headers": [], "query_string": b"", "app": app}
            route, _ = _match_route(Request(scope))
            found = getattr(route, "path", None)
            if found == path:
                break
        if found != path:
            missed.append((method, path, found))
    assert not missed, missed[:10]


def test_empty_form_text_stays_empty_string():
    from typing import Optional
    from fastapi import FastAPI, Form
    from fastapi.testclient import TestClient
    from utils.fastapi_compat import apply
    apply()
    mini = FastAPI()

    @mini.post("/f")
    def f(x: str = Form(...), z: Optional[str] = Form(None), n: int = Form(0)):
        return {"x": x, "z": z, "n": n}

    r = TestClient(mini).post("/f", data={"x": "", "z": "", "n": ""})
    assert r.status_code == 200 and r.json() == {"x": "", "z": "", "n": 0}, r.text
    assert TestClient(mini).post("/f", data={}).status_code == 422    # really missing -> still 422
