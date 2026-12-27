"""Isolated database, files and HTTP helpers for acceptance tests."""
import pytest
from asgi_lifespan import LifespanManager
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import db as database
from app.api import knowledge, stats
from app.config import settings
from app.main import app


@pytest.fixture
async def acceptance_client(tmp_path, monkeypatch):
    path = tmp_path / "acceptance.sqlite3"
    files = tmp_path / "files"
    backups = tmp_path / "backups"
    backups.mkdir()
    url = f"sqlite+aiosqlite:///{path}"
    engine = create_async_engine(url)
    event.listen(engine.sync_engine, "connect", database._set_sqlite_pragma)
    monkeypatch.setattr(database, "engine", engine)
    monkeypatch.setattr(database, "SessionLocal", async_sessionmaker(engine, expire_on_commit=False))
    monkeypatch.setattr(settings, "database_url", url)
    monkeypatch.setattr(settings, "files_dir", files)
    monkeypatch.setattr(knowledge, "KNOWLEDGE_DIR", files / "knowledge")
    monkeypatch.setattr(stats, "BACKUP_DIR", backups)
    async with LifespanManager(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            yield client
    await engine.dispose()


async def register(client, name):
    response = await client.post("/api/auth/register", json={"username": name, "password": "Acceptance-pass-123"})
    response.raise_for_status()
    return {"Authorization": f"Bearer {response.json()['token']}"}


async def post(client, headers, path, **kwargs):
    response = await client.post(path, headers=headers, **kwargs)
    assert response.is_success, response.text
    return response.json()


async def get(client, headers, path):
    response = await client.get(path, headers=headers)
    assert response.is_success, response.text
    return response.json()
