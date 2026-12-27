"""Application factory: middleware, routes, scheduler and error pages."""
import logging
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path

from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from starlette.exceptions import HTTPException as StarletteHTTPException

from .config import get_settings
from .db import SessionLocal, utcnow
from .jobs import tick
from .services import pipeline
from .web import api, pages

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)  # its INFO lines contain full URLs
logging.getLogger("apscheduler").setLevel(logging.WARNING)
log = logging.getLogger("docusense")
WEB = Path(__file__).parent / "web"


def _scheduled_tick() -> None:
    try:
        tick()
    except Exception as exc:
        log.error("scheduler pass failed error=%s", type(exc).__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    cfg = get_settings()
    cfg.check()
    pipeline.recover_interrupted()
    scheduler = None
    if cfg.scheduler_enabled:
        scheduler = BackgroundScheduler(timezone="UTC")
        scheduler.add_job(_scheduled_tick, "interval", seconds=cfg.scheduler_interval_seconds, max_instances=1, coalesce=True,
                          next_run_time=utcnow() + timedelta(seconds=5))  # catch up straight after a sleeping host wakes
        scheduler.start()
    yield
    if scheduler:
        scheduler.shutdown(wait=False)


def create_app() -> FastAPI:
    cfg = get_settings()
    app = FastAPI(title="DocuSense AI", version="1.0.0", lifespan=lifespan, docs_url=None if cfg.production else "/docs", redoc_url=None,
                  openapi_url=None if cfg.production else "/openapi.json")
    app.include_router(api.router)
    app.include_router(pages.router)
    app.mount("/static", StaticFiles(directory=WEB / "static"), name="static")

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if request.url.path.startswith("/api/import/"):
            limit = (cfg.max_upload_mb * cfg.max_files_per_upload + 1) * 1024 * 1024
            size = request.headers.get("content-length", "")
            if not size.isdigit():
                return JSONResponse({"detail": "Upload size missing."}, 411)
            if int(size) > limit:
                return JSONResponse({"detail": f"That's too much at once. Keep each file under {cfg.max_upload_mb} MB."}, 413)
        response = await call_next(request)
        headers = response.headers
        headers["X-Content-Type-Options"] = "nosniff"
        headers["X-Frame-Options"] = "DENY"
        headers["Referrer-Policy"] = "same-origin"
        headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        if request.url.path not in ("/docs", "/openapi.json"):
            headers["Content-Security-Policy"] = (
                "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; connect-src 'self'; "
                "form-action 'self' https://accounts.google.com; base-uri 'none'; frame-ancestors 'none'")
        if cfg.production:
            headers["Strict-Transport-Security"] = "max-age=31536000"
        if not request.url.path.startswith("/static/"):
            headers.setdefault("Cache-Control", "no-store")
        return response

    @app.get("/livez", include_in_schema=False)
    def live():
        """For the host's frequent checks: does not wake a database that scales to zero."""
        return {"status": "ok"}

    @app.get("/healthz", include_in_schema=False)
    def health():
        with SessionLocal() as db:
            db.execute(text("select 1"))
        return {"status": "ok"}

    @app.exception_handler(pages.NeedsLogin)
    async def needs_login(request: Request, exc):
        return RedirectResponse("/login", 303)

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, exc: RequestValidationError):
        first = exc.errors()[0]
        field = str(first["loc"][-1]).replace("_", " ")
        message = first["msg"].removeprefix("Value error, ")
        if first["type"] == "string_too_short" and field in ("password", "new"):
            message = "Use a password of at least 10 characters."
        elif first["type"] != "value_error":
            message = f"Check the {field}: {message[0].lower() + message[1:]}."
        return JSONResponse({"detail": message}, 422)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: HTTPException):
        path = request.url.path
        if path.startswith(("/api/", "/webhooks/")) or path.endswith(".ics"):
            return JSONResponse({"detail": exc.detail}, exc.status_code)
        return pages.templates.TemplateResponse(request, "error.html", {"code": exc.status_code}, status_code=exc.status_code)

    @app.exception_handler(Exception)
    async def crash(request: Request, exc: Exception):
        log.error("unhandled path=%s error=%s", request.url.path.split("/")[1:2], type(exc).__name__)
        if request.url.path.startswith("/api/"):
            return JSONResponse({"detail": "Something went wrong on the server. Try again in a moment."}, 500)
        return HTMLResponse(pages.templates.get_template("error.html").render(code=500), 500)

    return app


app = create_app()
