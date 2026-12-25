"""FastAPI application factory."""

from __future__ import annotations

import hashlib
import os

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
        # Open to every origin, and it has to be: the app runs as a web build too,
        # and an empty origin list means the browser refuses the first request no
        # matter how correct the server is. curl never saw it, because curl is not
        # a browser.
        #
        # `*` is safe here only because this API authenticates with a bearer token
        # in a header and not with a cookie: a hostile origin can send the request
        # and gets a 401 for its trouble. **If this ever moves to cookie sessions,
        # `*` must become an explicit origin list**, and `allow_credentials` must
        # stop being False at the same time - the two go together or the browser
        # rejects the response.
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_exception_handler(AppError, app_error_handler)
    app.include_router(api_router, prefix=settings.api_prefix)

    # The demo page exists so a person can try the product without curl. It is
    # never mounted in production: it has no auth of its own and is not a
    # product surface.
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

    @app.get("/version", tags=["ops"])
    def version() -> dict[str, str]:
        """What is actually running, so a deploy can be checked without a console.

        Three empty renders of the deploy dashboard in one hour, each costing a
        browser lease and a turn, while the only question that mattered was which
        commit the service is on. Render sets RENDER_GIT_COMMIT; the start time
        says whether the process restarted, and the prompt digest says whether the
        prompt bodies came with it - a commit that moved without the digest moving
        is a deploy that did not carry its change.
        """
        from final_engine import booklet_prompts

        return {
            "commit": os.environ.get("RENDER_GIT_COMMIT", "unknown")[:12],
            "branch": os.environ.get("RENDER_GIT_BRANCH", "unknown"),
            "started_at": STARTED_AT,
            "prompt_version": getattr(booklet_prompts, "PROMPT_VERSION", "unknown"),
            "env": settings.env,
            # The first eight hex characters of sha256 over the signing key. Not the
            # key and not reversible to it: it exists so two boots, or two instances,
            # can be told apart without anyone reading a secret. One value across a
            # dozen fetches means one key; two values mean a session minted on one
            # instance is refused by the other, which looks exactly like an expired
            # token from the outside.
            "jwt_key": hashlib.sha256(settings.jwt_secret.encode()).hexdigest()[:8],
        }

    return app


from datetime import datetime, timezone

STARTED_AT = datetime.now(timezone.utc).isoformat(timespec="seconds")

app = create_app()
