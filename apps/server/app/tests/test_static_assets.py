"""The single-port server can serve a pre-built variant without changing JS or CSS."""
import gzip
import os

from httpx import ASGITransport, AsyncClient
import pytest
from starlette.applications import Starlette
from starlette.routing import Mount

from app.static_assets import PublicAssets, mount_frontend


@pytest.mark.parametrize(("name", "mime"), [("app.js", "text/javascript"), ("theme.css", "text/css")])
async def test_gzip_variants_keep_type_body_and_cache_semantics(tmp_path, name, mime):
    src = tmp_path / name
    data = ("/* 笔记 */" * 1000).encode()
    src.write_bytes(data)
    packed = gzip.compress(data)
    (tmp_path / (name + ".gz")).write_bytes(packed)
    app = Starlette(routes=[Mount("/", app=PublicAssets(directory=tmp_path))])
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://local") as client:
        headers = {"accept-encoding": "br, GZip; q=0.6"}
        response = await client.get("/" + name, headers=headers)
        assert response.status_code == 200 and response.content == data
        assert response.headers["content-encoding"] == "gzip"
        assert int(response.headers["content-length"]) == len(packed)
        assert response.headers["content-type"].startswith(mime)
        assert "Accept-Encoding" in response.headers["vary"]
        etag = response.headers["etag"]
        head = await client.head("/" + name, headers=headers)
        assert not head.content and head.headers["etag"] == etag
        check = await client.get("/" + name, headers={**headers, "if-none-match": etag})
        assert check.status_code == 304 and "Accept-Encoding" in check.headers["vary"]
        for encoding in ("identity", "gzip;q=0, br", "gzip;q=invalid", "xgzip"):
            raw = await client.get("/" + name, headers={"accept-encoding": encoding, "if-none-match": etag})
            assert raw.status_code == 200 and raw.content == data
            assert "content-encoding" not in raw.headers and raw.headers["etag"] != etag
        part = await client.get("/" + name, headers={**headers, "range": "bytes=0-7"})
        assert part.status_code == 206 and part.content == data[:8]
        assert "content-encoding" not in part.headers


async def test_missing_stale_or_unrelated_variants_are_never_served(tmp_path):
    src = tmp_path / "editor.js"
    src.write_bytes(b"current")
    app = Starlette(routes=[Mount("/", app=PublicAssets(directory=tmp_path))])
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://local") as client:
        assert (await client.get("/editor.js")).content == b"current"
        gz = tmp_path / "editor.js.gz"
        gz.write_bytes(gzip.compress(b"outdated"))
        os.utime(gz, (1000000000, 1000000000))
        assert (await client.get("/editor.js")).content == b"current"
        (tmp_path / "missing.js.gz").write_bytes(b"orphan")
        assert (await client.get("/missing.js")).status_code == 404
        (tmp_path / "file.json").write_bytes(b"{}")
        (tmp_path / "file.json.gz").write_bytes(gzip.compress(b"unused"))
        assert (await client.get("/file.json")).content == b"{}"


async def test_page_fallback_never_claims_api_paths(tmp_path):
    from fastapi import FastAPI

    app = FastAPI()

    @app.post("/api/example")
    async def known():
        return {"ok": True}

    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<main>LifeOS</main>")
    (tmp_path / "sw.js").write_text("// worker")
    mount_frontend(app, tmp_path)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://local") as client:
        for path in ("/api", "/api/stats/backup-sync", "/api/missing"):
            for method in ("GET", "POST", "DELETE"):
                result = await client.request(method, path)
                assert result.status_code == 404 and result.json() == {"detail": "Not Found"}
        rejected = await client.get("/api/example")
        assert rejected.status_code == 405 and rejected.headers["allow"] == "POST"
        assert (await client.post("/api/example")).json() == {"ok": True}
        for path in ("/", "/index.html", "/timeline", "/apiary", "/sw.js"):
            response = await client.get(path)
            assert response.text == ("// worker" if path == "/sw.js" else "<main>LifeOS</main>")
            assert response.headers["cache-control"] == "no-cache"
        assert (await client.head("/timeline")).content == b""
