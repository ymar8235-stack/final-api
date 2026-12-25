"""FastAPI application factory."""

from __future__ import annotations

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
    """Serve the Flutter web bundle at the root, after every API route.

    The bundle's `index.html` carries `<base href="/">`, so it resolves its assets
    from the root: `/main.dart.js`, `/assets/...`, `/canvaskit/...`. Serving it
    under a prefix would 404 every one of them, which looks like a blank app.

    The mount is added **last**, so `/v1`, `/health`, `/version`, `/docs` and
    `/openapi.json` are matched first and keep their own handlers. Everything that
    is not a file falls back to `index.html`, because Flutter's router owns those
    paths - but never for the bundle's own files: a missing `main.dart.js` must be
    a loud 404, not HTML the browser then tries to parse as JavaScript.
    """
    root = os.environ.get("FINAL_WEB_ROOT") or os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "web"
    )
    if not os.path.isdir(root):
        return

    # Paths that are never the Flutter app, even when no route answers them. In
    # production the schema and the docs pages are deliberately not mounted, and
    # without this list the catch-all below turned that absence into a 200 with
    # the app's HTML - a caller asking for the schema got a web page and a status
    # code that said it worked. A path that does not exist has to say 404.
    never_fallback = (
        "assets/",
        "canvaskit/",
        "icons/",
        "v1/",
        "openapi.json",
        "docs",
        "redoc",
        "health",
        "version",
    )

    class SpaStaticFiles(StaticFiles):
        async def get_response(self, path: str, scope):
            name = path.lstrip("/")
            bundle_file = name.startswith(never_fallback)
            try:
                response = await super().get_response(path, scope)
            except StarletteHTTPException as exc:
                if exc.status_code == 404 and not bundle_file:
                    return await super().get_response("index.html", scope)
                raise
            if response.status_code == 404 and not bundle_file:
                return await super().get_response("index.html", scope)
            return response

    app.mount("/", SpaStaticFiles(directory=root, html=True), name="web")


def create_app() -> FastAPI:
    app = FastAPI(
        title="Final API",
        version="0.1.0",
        description="Arabic-first academic platform. API v1.",
        # The schema is a map of every route on the service, the ops surface
        # included: an anonymous GET /openapi.json answered 200 on the production
        # host, which hands out a list of what to probe before anyone probes. It
        # stays on everywhere else, where it is how the app is developed.
        openapi_url="/openapi.json" if settings.env != "production" else None,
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
            # A fingerprint of the signing key used to live here. It is a one-way
            # digest, not the key, but it let anyone with the page test a guessed
            # secret offline and tell whether two instances shared one, and it was
            # published anonymously on a production host. It is gone: telling two
            # boots apart is worth less than not answering that question in public.
        }

    # Mounted last on purpose: a mount at "/" takes every path it is offered, so
    # every API route - including /health and /version, which are declared below
    # the routers - has to be registered before it, or it answers with the app's
    # index page.
    _mount_web_app(app)

    return app


from datetime import datetime, timezone

STARTED_AT = datetime.now(timezone.utc).isoformat(timespec="seconds")

app = create_app()
