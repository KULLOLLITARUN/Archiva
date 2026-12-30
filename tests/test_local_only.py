"""The backend has no login: it stays on this computer, and other websites can't use it."""

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import main

ROOT = Path(main.__file__).parent
OURS = "http://localhost:3000"
OTHER = "https://example.com"


@pytest.fixture()
def client(monkeypatch):
    """Not used as a context manager, so the app's startup (database) doesn't run."""
    reached = []
    monkeypatch.setattr(main, "_probe_reached", reached, raising=False)
    client = TestClient(main.app)
    client.reached = reached
    return client


@pytest.fixture(autouse=True)
def _probe():
    """An endpoint that only records that it ran, in place of one that changes documents."""
    async def probe():
        main._probe_reached.append(1)
        return {"ok": True}
    main.app.add_api_route("/_probe", probe, methods=["GET", "POST", "DELETE"])
    yield
    main.app.router.routes[:] = [r for r in main.app.router.routes if getattr(r, "path", "") != "/_probe"]


@pytest.mark.parametrize("method", ["GET", "POST", "DELETE"])
@pytest.mark.parametrize("origin", [OTHER, "null", "http://localhost:3000.example.com", "https://localhost:3000", ""])
def test_another_website_is_refused_before_anything_runs(client, method, origin):
    response = client.request(method, "/_probe", headers={"Origin": origin})
    assert response.status_code == 403
    assert "access-control-allow-origin" not in response.headers
    assert client.reached == []


@pytest.mark.parametrize("origin", [OURS, "http://127.0.0.1:3000", "http://localhost:8000"])
def test_archivas_own_page_is_allowed(client, origin):
    response = client.post("/_probe", headers={"Origin": origin})
    assert response.status_code == 200 and client.reached == [1]
    assert response.headers["access-control-allow-origin"] == origin


def test_a_request_without_an_origin_still_works(client):
    assert client.post("/_probe").status_code == 200    # curl, scripts


def test_a_browsers_question_before_a_delete(client):
    ask = {"Access-Control-Request-Method": "DELETE"}
    assert client.options("/_probe", headers={"Origin": OURS, **ask}).status_code == 200
    assert client.options("/_probe", headers={"Origin": OTHER, **ask}).status_code == 403


@pytest.mark.parametrize("script", ["start.bat", "start.sh"])
def test_the_start_scripts_listen_on_this_computer_only(script):
    text = (ROOT / script).read_text(encoding="utf-8")
    assert re.findall(r"uvicorn main:app.*?--host (\S+)", text) == ["127.0.0.1"]
