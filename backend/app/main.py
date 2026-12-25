"""FastAPI application factory."""

from __future__ import annotations

import hashlib
import os

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from fastapi.middleware.cors import CORSMiddleware

from app.api.v1 import api_router
from app.core.config import get_settings
from app.core.errors import AppError, app_error_handler

settings = get_settings()


def _mount_web_app(app: FastAPI) -> None:
    """Serve the Flutter web bundle at `/app`, with the SPA fallback it needs.

    Flutter's router owns the paths under `/app`: `/app/library` is a screen, not a
    file, so a plain static mount answers 404 for every route a student reaches by
    tapping. The fallback hands back `index.html` for anything that is not a file,
    and the API keeps `/v1` to itself - the mount is under a prefix, so no existing
    route can be shadowed by it.

    The bundle is committed and replaced by `scripts/publish_web.sh`. It is served
    from the same service on purpose: no second host, no second deploy, no CORS.
    """
    root = os.environ.get("FINAL_WEB_ROOT") or os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "web"
    )
    if not os.path.isdir(root):
        return

    class SpaStaticFiles(StaticFiles):
        """Static files, with the app's own routes answered by its index.

        Starlette raises on a missing file rather than returning a 404 response, so
        both shapes are handled: a router path must not become a blank page.
        """

        async def get_response(self, path: str, scope):
            try:
                response = await super().get_response(path, scope)
            except StarletteHTTPException as exc:
                if exc.status_code == 404 and not path.startswith("assets/"):
                    return await super().get_response("index.html", scope)
                raise
            if response.status_code == 404 and not path.startswith("assets/"):
                return await super().get_response("index.html", scope)
            return response

    app.mount("/app", SpaStaticFiles(directory=root, html=True), name="app")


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
    _mount_web_app(app)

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
