"""Register the API on the application once, in the order specified by main."""
from collections.abc import Callable
from functools import partialmethod

from fastapi import FastAPI


class RouteGroup:
    """Keep only declarations until FastAPI can build each endpoint on the app.

    Constructing both a child router and an included route makes FastAPI build
    two copies of each dependency graph, validator and response field. Here the
    app's public add_api_route still owns validation, auth and OpenAPI.
    """

    def __init__(self, prefix: str = "", tags: list[str] | None = None):
        self.prefix = prefix
        self.tags = tags
        self._routes = []

    def _route(self, method: str, path: str, **options):
        def record(endpoint: Callable):
            self._routes.append((method, path, endpoint, options))
            return endpoint
        return record

    get = partialmethod(_route, "GET")
    post = partialmethod(_route, "POST")
    put = partialmethod(_route, "PUT")
    delete = partialmethod(_route, "DELETE")

    def register(self, app: FastAPI) -> None:
        for method, path, endpoint, options in self._routes:
            app.add_api_route(self.prefix + path, endpoint, methods=[method], tags=self.tags, **options)
