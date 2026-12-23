"""FastAPI application factory."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.v1 import api_router
from app.core.config import get_settings
from app.core.errors import AppError, app_error_handler

settings = get_settings()


def create_app() -> FastAPI:
    app = FastAPI(
        title="Final API",
        version="0.1.0",
        description="Arabic-first academic platform. API v1.",
        docs_url="/docs" if settings.env != "production" else None,
        redoc_url=None,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"] if settings.env == "local" else [],
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_exception_handler(AppError, app_error_handler)
    app.include_router(api_router, prefix=settings.api_prefix)

    # The demo page exists so a person can try the product without curl. It is
    # never mounted in production: it has no auth of its own and is not a
    # product surface. The condition is env alone on purpose - a flag that can
    # turn it on in production is a flag that will be on by accident, and this
    # page writes real accounts through /v1/auth/signup.
    if settings.env != "production":
        from app.api.demo import router as demo_router

        app.include_router(demo_router)

    # The booklet queue is drained in-process when no separate worker runs. Off by
    # default, because a laptop and a test run should not start a poller.
    if settings.booklet_worker_inline:
        from app.jobs.booklet_worker import start_inline_worker

        start_inline_worker()

    @app.get("/health", tags=["ops"])
    def health() -> dict[str, str]:
        return {"status": "ok", "env": settings.env}

    return app


app = create_app()
