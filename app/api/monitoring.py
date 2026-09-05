from secrets import compare_digest
from time import perf_counter
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from fastapi.routing import iter_route_contexts
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from starlette.responses import Response
from starlette.routing import BaseRoute, Match
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.monitoring import SearchMonitoring, monitoring_scope


class MonitoringMiddleware:
    def __init__(
        self, app: ASGIApp, monitoring: SearchMonitoring, routes: list[BaseRoute]
    ) -> None:
        self.app = app
        self.monitoring = monitoring
        self.routes = routes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        prefix = self.monitoring.settings.api_prefix
        if scope["type"] != "http" or scope["path"] in {
            "/metrics",
            "/metrics/",
            f"{prefix}/health",
            f"{prefix}/health/readiness",
        }:
            await self.app(scope, receive, send)
            return
        method = scope["method"]
        if method not in {
            "GET",
            "POST",
            "PUT",
            "PATCH",
            "DELETE",
            "HEAD",
            "OPTIONS",
            "TRACE",
            "CONNECT",
        }:
            method = "OTHER"
        # FastAPI 0.141 preserves the original APIRoute in scope, without include prefixes.
        # RouteContext exposes the effective, registered template without raw path labels.
        route_label = "__unmatched__"
        for route_context in iter_route_contexts(self.routes):
            match, _ = route_context.matches(scope)
            if match != Match.NONE and route_context.path is not None:
                route_label = route_context.path
                if match == Match.FULL:
                    break
        started = perf_counter()
        status = 500
        size = 0
        completed = False
        error_type = None

        async def observed_send(message: Message) -> None:
            nonlocal status, size, completed
            if message["type"] == "http.response.start":
                status = message["status"]
            elif message["type"] == "http.response.body":
                size += len(message.get("body", b""))
            await send(message)
            if message["type"] == "http.response.body" and not message.get(
                "more_body", False
            ):
                completed = True

        monitoring = self.monitoring
        monitoring.http_active.inc()
        with monitoring_scope(monitoring):
            try:
                await self.app(scope, receive, observed_send)
            except BaseException as exc:
                error_type = type(exc).__name__
                if not completed:
                    status = 500 if isinstance(exc, Exception) else 499
                raise
            finally:
                elapsed = perf_counter() - started
                route = route_label
                monitoring.http_requests.labels(method, route, str(status)).inc()
                monitoring.http_duration.labels(method, route).observe(elapsed)
                if completed:
                    monitoring.response_bytes.labels(route).observe(size)
                monitoring.http_active.dec()
                monitoring.event(
                    "http request completed",
                    method=method,
                    route=route,
                    status=status,
                    elapsed_ms=round(elapsed * 1000, 3),
                    response_bytes=size if completed else None,
                    error_type=error_type,
                    request_id=scope.get("state", {}).get("monitoring_request_id"),
                )


def monitoring_router(monitoring: SearchMonitoring) -> APIRouter:
    router = APIRouter()
    security = HTTPBasic(auto_error=False)

    @router.get("/metrics", include_in_schema=False)
    def metrics(
        credentials: Annotated[HTTPBasicCredentials | None, Depends(security)],
    ) -> Response:
        settings = monitoring.settings
        username_ok = compare_digest(
            (credentials.username if credentials else "").encode(),
            settings.monitoring_username.encode(),
        )
        password_ok = compare_digest(
            (credentials.password if credentials else "").encode(),
            (settings.monitoring_password or "").encode(),
        )
        if not credentials or not (username_ok and password_ok):
            raise HTTPException(
                status_code=401,
                detail="Monitoring authentication required",
                headers={"WWW-Authenticate": "Basic"},
            )
        return Response(
            generate_latest(monitoring.registry),
            headers={"Content-Type": CONTENT_TYPE_LATEST},
        )

    return router
