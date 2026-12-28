"""Serve the single-port frontend and precompressed public CSS and JavaScript."""
import stat

import anyio
from starlette.datastructures import Headers
from starlette.responses import FileResponse
from starlette.routing import Match, Route
from starlette.staticfiles import StaticFiles


def accepts_gzip(value: str) -> bool:
    # Prefer identity for absent or ambiguous encodings, gzip;q=0 and ranges.
    for item in value.lower().split(","):
        coding, *params = item.split(";")
        if coding.strip() != "gzip":
            continue
        if not params:
            return True
        key, _, quality = params[0].partition("=")
        try:
            return key.strip() == "q" and 0 < float(quality) <= 1
        except ValueError:
            return False
    return False


class PublicAssets(StaticFiles):
    def _compressed(self, path):
        # Keep Starlette's directory containment checks for both variants.
        try:
            gz_path, compressed = self.lookup_path(path + ".gz")
            if compressed and stat.S_ISREG(compressed.st_mode):
                _, original = self.lookup_path(path)
                if (original and stat.S_ISREG(original.st_mode)
                        and compressed.st_mtime_ns >= original.st_mtime_ns):
                    return gz_path, compressed
        except (OSError, ValueError):
            pass
        return None

    async def get_response(self, path, scope):
        if scope["method"] not in ("GET", "HEAD") or not path.endswith((".js", ".css")):
            return await super().get_response(path, scope)
        headers = Headers(scope=scope)
        variant = None
        if "range" not in headers and accepts_gzip(headers.get("accept-encoding", "")):
            variant = await anyio.to_thread.run_sync(self._compressed, path)
        if variant:
            response = self.file_response(*variant, scope)
            if isinstance(response, FileResponse):
                media = "text/css" if path.endswith(".css") else "text/javascript"
                response.headers["Content-Type"] = media + "; charset=utf-8"
                response.headers["Content-Encoding"] = "gzip"
        else:
            response = await super().get_response(path, scope)
        response.headers.add_vary_header("Accept-Encoding")
        return response


class _PageRoute(Route):
    # Even a partial GET match would turn unknown POSTs into HTTP 405 or
    # shadow a real endpoint's Allow header. Leave the API namespace alone.
    def matches(self, scope):
        match, child = super().matches(scope)
        if match != Match.NONE:
            path = child["path_params"]["full_path"]
            if path == "api" or path.startswith("api/"):
                return Match.NONE, {}
        return match, child


def mount_frontend(app, directory):
    root = directory.resolve()
    app.mount("/assets", PublicAssets(directory=root / "assets"), name="assets")
    if (root / "vditor").is_dir():
        app.mount("/vditor", PublicAssets(directory=root / "vditor"), name="vditor")

    async def page(request):
        path = request.path_params["full_path"]
        target = (root / path).resolve()
        if not path or not target.is_relative_to(root) or not target.is_file():
            target = root / "index.html"
        # Always revalidate both the shell and the service worker after an upgrade.
        headers = {"Cache-Control": "no-cache"} if target.name in ("index.html", "sw.js") else None
        return FileResponse(target, headers=headers)

    app.router.routes.append(_PageRoute("/{full_path:path}", page, methods=["GET"]))
