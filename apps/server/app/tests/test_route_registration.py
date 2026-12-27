"""Direct route registration must retain FastAPI's public behavior and hooks."""
from fastapi import HTTPException

from app.auth import get_current_user
from app.main import app
from .acceptance import acceptance_client, register


async def test_route_auth_validation_and_app_overrides(acceptance_client, monkeypatch):
    client = acceptance_client
    url = "/api/entries"
    assert (await client.get(url)).status_code == 401
    headers = await register(client, "registered-routes")
    assert (await client.get(url, headers=headers)).json() == []
    assert (await client.get(url + "?limit=201", headers=headers)).status_code == 422
    assert (await client.post("/api/search/quick", headers=headers, json={"q": "a" * 257})).status_code == 422

    async def deny():
        raise HTTPException(403, "override invoked")

    monkeypatch.setitem(app.dependency_overrides, get_current_user, deny)
    for path in (url, "/api/knowledge/library", "/api/timeline", "/api/goals/workspace"):
        result = await client.get(path, headers=headers)
        assert result.status_code == 403 and result.json()["detail"] == "override invoked"


def test_registered_paths_keep_prefixes_schema_tags_and_methods():
    paths = app.openapi()["paths"]
    assert set(paths["/api/entries"]) == {"get", "post"}
    assert paths["/api/entries"]["get"]["tags"] == ["entries"]
    assert paths["/api/entries"]["get"]["security"]
    assert "EntryOut" in str(paths["/api/entries"]["get"]["responses"]["200"])
    assert paths["/api/knowledge/search"]["get"]["tags"] == ["knowledge"]
    assert set(paths["/api/stats/import"]) == {"post", "put"}
    assert "get" in paths["/api/health"]
    assert all("//" not in path for path in paths)
