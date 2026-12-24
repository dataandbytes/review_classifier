"""HTTP API. Every /v1 route needs a sign-in token and a role."""

import logging
import os
import time
import uuid
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from prometheus_client import REGISTRY, start_http_server
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from governance import AlreadyDecided, GovernanceError, NotFound, make_engine
from privacy import redact
from profiles import available_profiles
from reviews import prepare
from service.auth import TokenVerifier, User, browser_sign_in, current_user, needs
from service.jobs import Conflict, Jobs
from service.logs import log, setup_logging
from service.metrics import LATENCY, REQUESTS, DatabaseCollector
from service.settings import database_url, number

logger = logging.getLogger("api")
MAX_REVIEWS = 1000
MAX_BODY_BYTES = 5_000_000
WEB = Path(__file__).parent / "web"


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ReviewIn(Strict):
    id: str = Field(min_length=1, max_length=200)
    title: str = Field("", max_length=500)
    text: str = Field(min_length=1, max_length=10_000)
    rating: float | None = Field(None, ge=1, le=5)
    date: str = Field("", max_length=100)


class JobIn(Strict):
    profile: str
    reviews: list[ReviewIn] = Field(min_length=1, max_length=MAX_REVIEWS)


class DecisionIn(Strict):
    changes: dict[str, StrictBool | StrictStr] = Field({}, description="Empty to confirm the labels, or the labels to replace")
    reason: str = Field("", max_length=2000, description="Required when there are changes")
    revise: bool = Field(False, description="Replace an earlier decision. Both stay in the audit log")


class ErasureIn(Strict):
    review_id: str = Field(min_length=1, max_length=200)


class BodyLimit:
    """Stop reading a request once it is too large, whatever length it claims to have."""

    def __init__(self, app, limit: int):
        self.app, self.limit = app, limit

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        body = b""
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            body += message.get("body", b"")
            if len(body) > self.limit:
                return await JSONResponse({"detail": f"The request is larger than {self.limit} bytes"}, 413)(scope, receive, send)
            if not message.get("more_body"):
                break
        sent = False

        async def replay():
            nonlocal sent
            if sent:
                return await receive()
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}

        await self.app(scope, replay, send)


def add_review_page(app: FastAPI, sign_in: dict):
    """A static page. It holds no data: everything it shows comes from /v1 with the reviewer's own token."""
    token_host = urlsplit(sign_in["token_url"])
    page_headers = {
        "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                                   f"connect-src 'self' {token_host.scheme}://{token_host.netloc}; "
                                   "base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
        "Referrer-Policy": "no-referrer",
    }

    @app.get("/", include_in_schema=False)
    def home():
        return RedirectResponse("/review/")

    @app.get("/review/", include_in_schema=False)
    def page():
        return FileResponse(WEB / "index.html", headers=page_headers)

    @app.get("/review/config", include_in_schema=False)
    def config():
        return sign_in

    @app.get("/review/app.js", include_in_schema=False)
    def script():
        return FileResponse(WEB / "app.js", media_type="text/javascript")

    @app.get("/review/style.css", include_in_schema=False)
    def style():
        return FileResponse(WEB / "style.css", media_type="text/css")


def create_app(engine, verifier) -> FastAPI:
    docs = os.environ.get("ENABLE_DOCS") == "true"
    app = FastAPI(title="Review defect classifier", version="1", docs_url="/docs" if docs else None,
                  redoc_url=None, openapi_url="/openapi.json" if docs else None)
    app.state.verifier = verifier
    jobs = Jobs(engine, actor="api")
    store = jobs.store

    @app.middleware("http")
    async def observe(request: Request, call_next):
        start, request_id = time.perf_counter(), uuid.uuid4().hex
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
            response.headers["X-Request-ID"] = request_id
            response.headers["Cache-Control"] = "no-store"
            response.headers["X-Content-Type-Options"] = "nosniff"
            return response
        finally:
            took = time.perf_counter() - start
            route = getattr(request.scope.get("route"), "path", "unmatched")
            REQUESTS.labels(request.method, route, status).inc()
            LATENCY.labels(request.method, route).observe(took)
            log(logger, "request", method=request.method, route=route, status=status, seconds=round(took, 3),
                request_id=request_id, user=getattr(request.state, "user", None))

    app.add_middleware(BodyLimit, limit=MAX_BODY_BYTES)

    @app.exception_handler(GovernanceError)
    async def invalid(_: Request, e: GovernanceError):
        status = 404 if isinstance(e, NotFound) else 409 if isinstance(e, (Conflict, AlreadyDecided)) else 422
        return JSONResponse({"detail": str(e)}, status)

    @app.exception_handler(RequestValidationError)
    async def bad_request(_: Request, e: RequestValidationError):
        # The default answer repeats the input, which may hold personal data.
        return JSONResponse({"detail": [{"loc": x["loc"], "msg": x["msg"]} for x in e.errors()]}, 422)

    @app.exception_handler(SQLAlchemyError)
    async def database_down(_: Request, e: SQLAlchemyError):
        log(logger, "database error", logging.ERROR, error=type(e).__name__)
        return JSONResponse({"detail": "The database is not available"}, 503)

    def readable_job(job_id: str, user: User) -> dict:
        job = jobs.job(job_id)
        if job["created_by"] != user.subject and not user.roles & {"reviewer", "auditor"}:
            raise NotFound(f"There is no job {job_id}")  # do not reveal that it exists
        return job

    @app.get("/healthz")
    def healthz():
        return {"status": "ok"}

    @app.get("/readyz")
    def readyz():
        with engine.begin() as conn:
            conn.execute(text("SELECT 1 FROM jobs LIMIT 1"))
        return {"status": "ready"}

    if sign_in := browser_sign_in():
        add_review_page(app, sign_in)

    @app.get("/v1/me")
    def me(user: Annotated[User, Depends(current_user)]):
        return {"user": user.subject, "roles": sorted(user.roles)}

    @app.post("/v1/jobs", status_code=202)
    def submit(body: JobIn, response: Response, user: Annotated[User, Depends(needs("submitter"))],
               idempotency_key: Annotated[str | None, Header(max_length=200)] = None):
        if body.profile not in available_profiles():
            raise HTTPException(422, f"Unknown profile. Available: {', '.join(available_profiles())}")
        if len({r.id for r in body.reviews}) != len(body.reviews):
            raise HTTPException(422, "Review IDs must be unique within a job")
        reviews, info = prepare([r.model_dump() for r in body.reviews])
        if not reviews:
            raise HTTPException(422, "No review has any text")
        job_id, created = jobs.submit(reviews, info, body.profile, user.subject, idempotency_key)
        if not created:
            response.status_code = 200
        return {"job_id": job_id, "created": created, **info}

    @app.get("/v1/jobs/{job_id}")
    def get_job(job_id: str, user: Annotated[User, Depends(needs("submitter", "reviewer", "auditor"))]):
        return readable_job(job_id, user)

    @app.get("/v1/jobs/{job_id}/results")
    def get_results(job_id: str, user: Annotated[User, Depends(needs("submitter", "reviewer", "auditor"))],
                    offset: Annotated[int, Query(ge=0)] = 0, limit: Annotated[int, Query(ge=1, le=500)] = 100):
        job = readable_job(job_id, user)
        return {"job_id": job_id, "total": job["total"], "waiting_for_review": job["waiting_for_review"],
                "results": jobs.results(job_id, offset, limit)}

    @app.get("/v1/queue")
    def list_queue(user: Annotated[User, Depends(needs("reviewer"))], after: Annotated[int, Query(ge=0)] = 0,
                   limit: Annotated[int, Query(ge=1, le=200)] = 50):
        return {"pending": store.pending_count(), "items": store.items(pending_only=True, after=after, limit=limit)}

    @app.get("/v1/queue/{item_id}")
    def get_item(item_id: int, user: Annotated[User, Depends(needs("reviewer"))]):
        return store.item(item_id)

    @app.post("/v1/queue/{item_id}/decision")
    def decide(item_id: int, body: DecisionIn, user: Annotated[User, Depends(needs("reviewer"))]):
        return store.decide(item_id, body.changes, redact(body.reason)[0], body.revise, actor=user.subject)

    @app.get("/v1/audit/verify")
    def verify_audit(user: Annotated[User, Depends(needs("auditor"))],
                     expect: Annotated[str | None, Query(pattern="^[0-9a-f]{64}$")] = None):
        try:
            entries, latest = store.verify()
        except GovernanceError as e:
            return {"intact": False, "problem": str(e)}
        if expect and not store.has_hash(expect):
            return {"intact": False, "problem": "The hash you kept is not in this log. Entries were removed or rewritten"}
        return {"intact": True, "entries": entries, "latest_hash": latest}

    @app.post("/v1/erasures")
    def erase(body: ErasureIn, user: Annotated[User, Depends(needs("admin"))]):
        return {"copies_erased": jobs.erase_review(body.review_id, user.subject)}

    return app


def main():
    import uvicorn

    setup_logging()
    engine = make_engine(database_url())
    app = create_app(engine, TokenVerifier())
    REGISTRY.register(DatabaseCollector(engine))
    start_http_server(number("METRICS_PORT", 9100))  # a separate port, so it can stay on the private network
    uvicorn.run(app, host="0.0.0.0", port=number("PORT", 8000), access_log=False, log_config=None, server_header=False)


if __name__ == "__main__":
    main()
