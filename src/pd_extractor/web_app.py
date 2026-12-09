from __future__ import annotations

import argparse
import base64
import binascii
import json
import logging
import os
import re
import secrets
import sys
import tempfile
import time
import uuid
import threading
import sqlite3
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime
from pathlib import Path

import uvicorn
from fastapi import BackgroundTasks, FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response

from . import hosted_catalogue, hosted_uploads
from .career_explorer_reference_data import build_reference_payloads
from .career_explorer_ui import render_career_explorer
from .classifications import classification_rows, seed_classification_references, update_classification_references
from .config import WebSettings, web_settings
from .database import (
    assign_job_family_mappings,
    connect_database,
    database_object_exists,
    import_document,
    initialise_database,
    job_family_mappings_for_pd,
)
from .extractor import extract_document
from .intelligence_app import (
    ADMIN_HTML,
    APP_VERSION,
    HTML_V2,
    _classification_backup_path,
    _classifications_csv,
    _embedder,
    _safe_docx_filename,
    _safe_workbook_filename,
    _similar_json,
    _to_jsonable,
    _uploaded_job_family_path,
    _uploaded_pd_path,
    career_explorer_neighbours,
    job_family_import_status,
    pd_detail,
    resolve_pd_identifier,
    search_pds,
    validation_queue,
    render_application_shell,
    render_classification_admin,
)
from .intelligence_prepare import prepare_pd_intelligence, pending_framework_embeddings
from .mapping_assistant_ui import build_mapping_assistant_payload, render_mapping_assistant
from .mapping_suggestions import (
    framework_similarity_scores_for_pd,
    framework_similarity_scores_for_query,
    suggest_mappings_for_pd,
    suggest_mappings_for_query,
)
from .similarity import find_similar_roles, search_roles
from .reference_workbook import (
    apply_reference_workbook,
    export_reference_workbook,
    validate_reference_workbook,
)
from .onet_review_api import make_router as onet_review_router, is_review_write, review_origin_allowed
from .hosted_login import LOGIN_PATHS, install_hosted_login, login_redirect, session_user
from .development_api import make_router as development_router, is_development_write
from .validation_app import (
    confirm_validation,
    get_validated_export,
    get_validation_record,
    list_validation_records,
    render_validation_app,
    save_validation_draft,
)


LOGGER = logging.getLogger("pd_management.web")
REFERENCE_WORKBOOK_MAX_BYTES = 20 * 1024 * 1024
SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self' 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
        "connect-src 'self'; font-src 'self'; frame-ancestors 'none'; "
        "base-uri 'self'; form-action 'self'"
    ),
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), geolocation=(), microphone=()",
    "Strict-Transport-Security": "max-age=31536000",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
}
EXPLORER_DEMO_PATHS = {
    "/",
    "/career-explorer",
    "/api/career-explorer/neighbours",
    "/api/career-explorer/candidates",
    "/api/version",
    "/health/live",
    "/health/ready",
}
POC_PUBLIC_PATHS = {"/health/ready"}  # Railway readiness probe
# Shared stylesheet and typeface. Public so the sign-in page can use them.
ASSET_DIRECTORY = Path(__file__).with_name("static")
ASSET_TYPES = {
    "cpe.css": "text/css; charset=utf-8",
    "public-sans-latin-wght-normal.woff2": "font/woff2",
    "public-sans-latin-wght-italic.woff2": "font/woff2",
}


def _is_asset(path: str) -> bool:
    return path.startswith("/assets/") and path[len("/assets/"):] in ASSET_TYPES
POC_DISABLED_PATHS = {
    # The hosted PoC intentionally omits the local ML runtime. Stored similarity
    # data remains readable, but free-text searches requiring a live model do not.
    "/api/search",
}
POC_READ_ONLY_POST_PATHS = {"/api/reference-data-workbook/preview"}


class JsonFormatter(logging.Formatter):
    """Emit machine-readable operational logs without request content or query data."""

    def format(self, record: logging.LogRecord) -> str:
        event = {
            "timestamp": datetime.now().astimezone().isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "event": record.getMessage(),
        }
        for field in ("environment", "request_id", "method", "path", "status", "duration_ms"):
            value = getattr(record, field, None)
            if value is not None:
                event[field] = value
        if record.exc_info:
            event["exception"] = self.formatException(record.exc_info)
        return json.dumps(event, ensure_ascii=False)


def configure_logging(level: str) -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    LOGGER.handlers.clear()
    LOGGER.addHandler(handler)
    LOGGER.setLevel(level.upper())
    LOGGER.propagate = False


def _safe_exception_summary(error: Exception) -> str:
    """Return useful diagnostics without emitting configured database credentials."""
    detail = str(error)
    for variable in ("PGPASSWORD", "PD_MANAGEMENT_ADMIN_PASSWORD"):
        secret = os.environ.get(variable, "")
        if secret:
            detail = detail.replace(secret, "[redacted]")
    detail = re.sub(
        r"(?i)(postgres(?:ql)?://[^:/\s]+:)[^@\s]+(@)",
        r"\1[redacted]\2",
        detail,
    )
    return " ".join(detail.split())[:1000] or "no error message"


def _json(value: object, status: int = 200) -> JSONResponse:
    return JSONResponse(value, status_code=status)


def _decode_reference_workbook_payload(payload: object) -> tuple[str, bytes]:
    if not isinstance(payload, dict):
        raise ValueError("Invalid upload payload")
    filename = _safe_workbook_filename(str(payload.get("filename") or ""))
    encoded = str(payload.get("content_base64") or "")
    if not encoded or len(encoded) > (REFERENCE_WORKBOOK_MAX_BYTES * 4 // 3) + 8:
        raise ValueError("The workbook is empty or exceeds the 20 MB upload limit")
    try:
        content = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as error:
        raise ValueError("Workbook content is not valid base64") from error
    if not content or len(content) > REFERENCE_WORKBOOK_MAX_BYTES:
        raise ValueError("The workbook is empty or exceeds the 20 MB upload limit")
    return filename, content


def _valid_basic_credentials(request: Request, settings: WebSettings) -> bool:
    authorization = request.headers.get("Authorization", "")
    if not authorization.startswith("Basic "):
        return False
    try:
        decoded = base64.b64decode(authorization[6:], validate=True).decode("utf-8")
        username, password = decoded.split(":", 1)
    except (ValueError, UnicodeDecodeError):
        return False
    return bool(
        settings.admin_username
        and settings.admin_password
        and secrets.compare_digest(username, settings.admin_username)
        and secrets.compare_digest(password, settings.admin_password)
    )


def _initialise(settings: WebSettings) -> None:
    if settings.database_url:
        # Cloud schemas are changed only by the explicit migration command.
        return
    with _connect(settings) as connection:
        initialise_database(connection)
        seed_classification_references(connection)
        from .pd_preparation import install_preparation_schema
        install_preparation_schema(connection)
        if settings.deployment_profile == 'full':
            from .activity_admin import install_local
            install_local(connection)


def _connect(settings: WebSettings):
    return connect_database(
        settings.database_path,
        settings.database_url,
        read_only=settings.deployment_profile in {"explorer-demo", "admin-poc-readonly"},
    )


@contextmanager
def _pd_write_connection(settings, pd_id):
    if settings.database_url:
        with hosted_uploads.connect(settings) as connection:
            connection.execute('SELECT pg_advisory_xact_lock(hashtext(?))', (f'hosted-pd-edit:{pd_id}',))
            hosted_uploads.require_uploaded(connection, pd_id)
            yield connection
    else:
        with _connect(settings) as connection:
            yield connection


def _checked_draft(connection, pd_id, payload):
    draft = payload['draft']
    current = connection.execute('SELECT source_filename FROM position_descriptions WHERE id=?', (pd_id,)).fetchone()
    if not current:
        raise KeyError(pd_id)
    if not isinstance(draft, dict) or not isinstance(draft.get('pd_record'), dict):
        raise ValueError('Invalid PD draft')
    if draft['pd_record'].get('source_filename') != current['source_filename']:
        raise ValueError('The source document identity cannot be changed.')
    return draft


def _validate_settings(settings: WebSettings) -> None:
    if settings.deployment_profile not in {"full", "explorer-demo", "admin-poc-readonly"}:
        raise ValueError(
            "PD_MANAGEMENT_DEPLOYMENT_PROFILE must be 'full', 'explorer-demo' "
            "or 'admin-poc-readonly'"
        )
    if settings.database_url:
        if not settings.database_url.lower().startswith(("postgresql://", "postgres://")):
            raise ValueError("PD_MANAGEMENT_DATABASE_URL must be a PostgreSQL connection URL")
        if settings.deployment_profile not in {"explorer-demo", "admin-poc-readonly"}:
            raise ValueError(
                "PostgreSQL is currently restricted to read-only deployment profiles"
            )
    if settings.deployment_profile == "admin-poc-readonly" and not (
        settings.admin_username and settings.admin_password
    ):
        raise ValueError(
            "admin-poc-readonly requires PD_MANAGEMENT_ADMIN_USERNAME and "
            "PD_MANAGEMENT_ADMIN_PASSWORD"
        )


def _database_is_ready(settings: WebSettings) -> bool:
    with _connect(settings) as connection:
        connection.execute("SELECT 1").fetchone()
        if settings.require_data:
            row = connection.execute(
                "SELECT COUNT(*) AS role_count FROM position_descriptions"
            ).fetchone()
            count = int(row["role_count"])
            if count < 1 or not database_object_exists(connection, "role_neighbours"):
                return False
    return True


def create_app(settings: WebSettings | None = None) -> FastAPI:
    settings = settings or web_settings()
    _validate_settings(settings)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        _initialise(settings)
        if settings.admin_login_enabled and settings.deployment_profile=='full':
            with _connect(settings) as connection:
                connection.execute('CREATE TABLE IF NOT EXISTS admin_accounts(username TEXT PRIMARY KEY, salt TEXT NOT NULL, password_hash TEXT NOT NULL)')
                connection.commit()
        LOGGER.info("application_started", extra={"environment": settings.environment})
        yield
        LOGGER.info("application_stopped")

    app = FastAPI(
        title="PD Management System",
        version=APP_VERSION,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.include_router(onet_review_router())
    from .activity_admin import router as activity_router
    app.include_router(activity_router(settings, _connect))
    if os.environ.get("PD_ACCOUNTABILITY_ENABLED")=="1":
        from .accountability_hosted import build_app
        app.mount("/accountability-review",build_app())
    app.include_router(development_router(settings, _connect))
    from .local_activity_picker import install as install_picker
    from .hosted_activity_picker import cached_result
    install_picker(app, lambda: _connect(settings), settings.database_path.parent,
                   hosted_cache=cached_result if settings.database_url else None)
    catalogue_enabled = hosted_catalogue.enabled(settings)
    session_secret = os.environ.get("PD_MANAGEMENT_SESSION_SECRET") or None
    if settings.deployment_profile == "admin-poc-readonly":
        install_hosted_login(app, settings, session_secret)

    @app.get("/assets/{name}")
    def asset(name: str):
        if name not in ASSET_TYPES:
            return _json({"error": "Not found"}, 404)
        return FileResponse(ASSET_DIRECTORY / name, media_type=ASSET_TYPES[name],
                            headers={"Cache-Control": "public, max-age=86400"})
    uploads_enabled = hosted_uploads.enabled(settings)
    onet_writes_enabled = bool(settings.database_url and os.environ.get('PD_ACTIVITY_REVIEW_DATABASE_URL'))

    @app.middleware("http")
    async def operational_controls(request: Request, call_next):
        request_id = request.headers.get("X-Request-ID", str(uuid.uuid4()))[:128]
        started = time.perf_counter()
        path = request.url.path
        if (
            settings.deployment_profile == "explorer-demo"
            and (
                request.method != "GET"
                or (path not in EXPLORER_DEMO_PATHS and not _is_asset(path))
            )
        ):
            response = _json({"error": "Not found"}, 404)
        elif settings.deployment_profile == "admin-poc-readonly" and path in LOGIN_PATHS:
            # Sign-in, sign-out: same-site only, never behind the session check.
            if request.method == "POST" and (
                request.headers.get("sec-fetch-site") == "cross-site" or not review_origin_allowed(request)
            ):
                response = _json({"error": "Cross-site sign-in rejected"}, 403)
            else:
                response = await call_next(request)
        elif settings.deployment_profile == "admin-poc-readonly" and (
            path not in POC_PUBLIC_PATHS and not _is_asset(path)
        ):
            authenticated = session_user(request, settings, session_secret) or _valid_basic_credentials(request, settings)
            if not authenticated:
                # API callers get JSON; people are sent to the sign-in page.
                # No WWW-Authenticate header, so browsers never show the pop-up.
                response = (
                    _json({"error": "Please sign in to continue."}, 401)
                    if path.startswith("/api/") or request.method != "GET"
                    else login_redirect(request)
                )
            elif (is_review_write(request) or is_development_write(request) or hosted_uploads.is_upload_write(request) or hosted_catalogue.write_request(request)) and (
                (hosted_catalogue.write_request(request) and request.headers.get("content-type","").split(";")[0] != "application/json") or
                (is_review_write(request) and request.headers.get('X-Review-Request') != '1')
                or (is_development_write(request) and request.headers.get('X-Development-Request') != '1')
                or request.headers.get('sec-fetch-site') == 'cross-site'
                or not review_origin_allowed(request)
            ):
                response = _json({'error': 'Cross-site review request rejected'}, 403)
            elif (
                request.method != "GET"
                and request.url.path not in POC_READ_ONLY_POST_PATHS
                and not (onet_writes_enabled and is_review_write(request))
                and not is_development_write(request)
                and not (uploads_enabled and hosted_uploads.is_upload_write(request))
                and not (catalogue_enabled and hosted_catalogue.write_request(request))
            ):
                response = _json({"error": "Hosted administration is read-only"}, 405)
            elif request.url.path in POC_DISABLED_PATHS and not catalogue_enabled:
                response = _json(
                    {"error": "Semantic search is disabled in the hosted PoC"}, 503
                )
            else:
                request.state.onet_reviewer = settings.admin_username
                try:
                    response = await call_next(request)
                except Exception as error:
                    LOGGER.exception(
                        "request_failed: %s: %s",
                        type(error).__name__,
                        _safe_exception_summary(error),
                        extra={"request_id": request_id, "path": request.url.path},
                    )
                    response = _json(
                        {"error": "Internal server error", "request_id": request_id}, 500
                    )
        else:
            try:
                if is_development_write(request) and (request.headers.get('X-Development-Request') != '1' or request.headers.get('sec-fetch-site') == 'cross-site' or not review_origin_allowed(request)):
                    return _json({'error': 'Cross-site development request rejected'}, 403)
                response = await call_next(request)
            except Exception as error:
                LOGGER.exception(
                    "request_failed: %s: %s",
                    type(error).__name__,
                    _safe_exception_summary(error),
                    extra={"request_id": request_id, "path": request.url.path},
                )
                response = _json({"error": "Internal server error", "request_id": request_id}, 500)
        response.headers["X-Request-ID"] = request_id
        for name, value in SECURITY_HEADERS.items():
            response.headers[name] = value
        if request.url.path in {'/validation', '/mapping-assistant'} and request.query_params.get('embedded') == '1':
            response.headers['Content-Security-Policy'] = SECURITY_HEADERS['Content-Security-Policy'].replace("frame-ancestors 'none'", "frame-ancestors 'self'")
            response.headers['X-Frame-Options'] = 'SAMEORIGIN'
        protected_poc_response = (
            settings.deployment_profile == "admin-poc-readonly"
            and request.url.path not in POC_PUBLIC_PATHS
            and not _is_asset(request.url.path)
        )
        if request.url.path == "/" or request.url.path.endswith("explorer") or response.headers.get("content-type", "").startswith("application/json") or protected_poc_response:
            response.headers["Cache-Control"] = "no-store"
        if protected_poc_response:
            response.headers["Vary"] = "Authorization, Cookie"
        LOGGER.info(
            "request_completed",
            extra={
                "request_id": request_id,
                "method": request.method,
                "path": request.url.path,
                "status": response.status_code,
                "duration_ms": round((time.perf_counter() - started) * 1000, 1),
            },
        )
        return response

    @app.get("/health/live")
    def health_live():
        return {"status": "ok"}

    @app.get("/health/ready")
    def health_ready():
        try:
            if _database_is_ready(settings):
                return {"status": "ready"}
            return _json({"status": "not_ready"}, 503)
        except Exception:
            return _json({"status": "not_ready"}, 503)

    @app.get("/")
    def home():
        if settings.deployment_profile == "explorer-demo":
            return RedirectResponse("/career-explorer", status_code=302)
        if catalogue_enabled:
            shell = render_application_shell(read_only=False, onet_review_enabled=onet_writes_enabled, uploads_enabled=uploads_enabled)
            return HTMLResponse(shell.replace('</head>', '<script>if(!location.hash)location.replace("/admin")</script></head>', 1))
        return HTMLResponse(
            render_application_shell(
                read_only=settings.deployment_profile == "admin-poc-readonly" and not catalogue_enabled,
                onet_review_enabled=onet_writes_enabled,
                uploads_enabled=uploads_enabled,
            )
        )

    @app.get('/admin/upload')
    def hosted_upload_page():
        if not uploads_enabled:
            return _json({'error': 'Hosted uploads are not configured'}, 503)
        return HTMLResponse(Path(__file__).with_name('templates').joinpath('hosted_upload.html').read_text(encoding='utf-8'))

    @app.get("/pd-preparation")
    def pd_preparation_page():
        return HTMLResponse(Path(__file__).with_name('templates').joinpath('pd_preparation.html').read_text(encoding='utf-8'))

    @app.get('/admin/catalogue')
    def catalogue_page():
        return HTMLResponse(Path(__file__).with_name('templates').joinpath('catalogue_admin.html').read_text(encoding='utf-8'))

    @app.get('/api/catalogue')
    def catalogue_list(request: Request):
        from .catalogue_admin import catalogue_rows
        with _connect(settings) as connection:
            try:
                return catalogue_rows(connection, dict(request.query_params))
            except ValueError as error:
                return _json({'error':str(error)},400)

    @app.get('/api/catalogue/{pd_id}/history')
    def catalogue_history(pd_id: int):
        from .catalogue_admin import history
        with _connect(settings) as connection:
            return {'rows':history(connection,pd_id)}

    @app.post('/api/catalogue/{pd_id}/reference')
    async def catalogue_reference(pd_id: int,request: Request):
        from .archive_references import change_reference
        payload=await request.json()
        if not isinstance(payload,dict): return _json({'error':'Invalid reference request'},400)
        with hosted_catalogue.writer(settings, _connect) as connection:
            try:
                return change_reference(connection,pd_id,payload,getattr(request.state,'admin_actor',None) or 'Local administrator')
            except KeyError: return _json({'error':'Role not found'},404)
            except ValueError as error: return _json({'error':str(error)},400)

    @app.post('/api/catalogue/{pd_id}/status')
    async def catalogue_status(pd_id: int, request: Request):
        from .catalogue_admin import change_status
        payload = await request.json()
        if not isinstance(payload,dict): return _json({'error':'Invalid status request'},400)
        with hosted_catalogue.writer(settings, _connect) as connection:
            try:
                return change_status(connection,pd_id,payload,getattr(request.state,'admin_actor',None) or settings.admin_username or 'Local session (no login)')
            except KeyError:
                return _json({'error':'Role not found'},404)
            except ValueError as error:
                return _json({'error':str(error)},400)

    @app.get("/api/pds/{pd_id}/preparation")
    def pd_preparation_status(pd_id: int):
        from .pd_preparation import preparation_status
        with _connect(settings) as connection:
            if not database_object_exists(connection, 'pd_pathway_preparation'):
                return _json({'error':'PD preparation is available in the updated local database.'},409)
            try:
                return preparation_status(connection,pd_id,settings.model_name)
            except KeyError:
                return _json({'error':'PD not found'},404)

    @app.post("/api/pds/{pd_id}/preparation")
    async def pd_preparation_save(pd_id: int, request: Request):
        from .pd_preparation import save_preparation
        payload=await request.json()
        if not isinstance(payload,dict): return _json({'error':'Invalid preparation request'},400)
        with hosted_catalogue.writer(settings, _connect) as connection:
            try:
                return save_preparation(connection,pd_id,payload)
            except KeyError:
                return _json({'error':'PD not found'},404)
            except ValueError as error:
                return _json({'error':str(error)},400)

    def explorer_page(request):
        from .activity_admin import published
        with hosted_catalogue.writer(settings, _connect) as connection:
            from .matrix_suggestions import matrix_ratings
            eligible_codes = matrix_ratings() if request.query_params.get("ranking") == "matrix" else None
            route_payload, constellation_payload = build_reference_payloads(connection, eligible_codes=eligible_codes)
            if settings.database_url and os.environ.get('PD_ACTIVITY_REVIEW_DATABASE_URL'):
                from contextlib import closing
                from .onet_review_api import cloud_connector
                with closing(cloud_connector()) as reviews:
                    published(reviews,constellation_payload)
            elif not settings.database_url and database_object_exists(connection,'work_item_events'):
                published(connection,constellation_payload)
        return render_career_explorer(route_payload, constellation_payload)

    @app.get("/career-explorer")
    def career_explorer(request: Request):
        return HTMLResponse(explorer_page(request))

    @app.get('/admin/career-explorer')
    def administrator_explorer(request: Request):
        html = explorer_page(request)
        return HTMLResponse(html.replace('<body>', '<body><div style="padding:8px 24px;background:#ECE6DC;color:#22272B;font:14px var(--font)">Administrator testing · <a href="/admin/catalogue">Job catalogue admin</a> · <a href="/">Home</a></div>', 1))

    @app.get("/api/career-explorer/candidates")
    def constellation_candidates(request: Request):
        from .constellation_service import ranked_explorer_candidates
        with _connect(settings) as connection:
            try:
                if request.query_params.get("ranking") == "matrix":
                    from .matrix_suggestions import matrix_candidates
                    return _json(matrix_candidates(connection, request.query_params.get("role_id", ""),
                                                   allow_down=request.query_params.get("allow_down", "false") == "true"))
                return _json(ranked_explorer_candidates(connection,
                    request.query_params.get("role_id", ""),
                    allow_down=request.query_params.get("allow_down", "false") == "true"))
            except KeyError:
                return _json({"error": "Role not found"}, 404)

    @app.get("/api/career-explorer/neighbours")
    def neighbours(request: Request):
        role_id = request.query_params.get("role_id", "").strip()
        try:
            cursor = int(request.query_params.get("cursor", "0"))
        except ValueError:
            return _json({"error": "cursor must be an integer"}, 400)
        anchored = tuple(item.strip() for value in request.query_params.getlist("anchored") for item in value.split(",") if item.strip())
        with _connect(settings) as connection:
            try:
                payload = career_explorer_neighbours(connection, role_id, cursor=cursor, anchored_role_ids=anchored)
            except KeyError:
                return _json({"error": "Role not found"}, 404)
        return _json(payload)

    @app.get("/mapping-assistant")
    def mapping_assistant(request: Request):
        requested_pd = request.query_params.get("pd", "")
        with _connect(settings) as connection:
            pd_id = resolve_pd_identifier(connection, requested_pd)
            if pd_id is None:
                return RedirectResponse("/#mapping", status_code=302)
            detail = pd_detail(connection, pd_id)
            if detail is None:
                return _json({"error": "Not found"}, 404)
            embedding = connection.execute(
                "SELECT 1 FROM embeddings WHERE source_type = 'pd' AND source_id = ? AND model_name = ?",
                (str(pd_id), settings.model_name),
            ).fetchone()
            if embedding is None or pending_framework_embeddings(connection, settings.model_name):
                template = Path(__file__).with_name('templates') / 'mapping_preparation.html'
                return HTMLResponse(template.read_text(encoding='utf-8').replace('__PD_ID__', str(pd_id)))
            similar = find_similar_roles(connection, pd_id, model_name=settings.model_name, limit=50, reference_only=True)
            scores = framework_similarity_scores_for_pd(connection, pd_id, model_name=settings.model_name)
            payload = build_mapping_assistant_payload(
                connection, detail, job_family_mappings_for_pd(connection, pd_id), _similar_json(connection, similar), scores
            )
        return HTMLResponse(
            render_mapping_assistant(
                payload,
                read_only=settings.deployment_profile == "admin-poc-readonly" and not catalogue_enabled,
            )
        )

    @app.get("/admin/classifications")
    def classification_admin():
        return HTMLResponse(
            render_classification_admin(
                read_only=settings.deployment_profile == "admin-poc-readonly" and not catalogue_enabled
            )
        )

    @app.get("/validation")
    def validation_workspace(request: Request):
        writable = False
        if uploads_enabled and request.query_params.get('pd', '').isdigit():
            with _connect(settings) as connection:
                writable = bool(connection.execute('SELECT 1 FROM pd_source_documents WHERE position_description_id=?', (int(request.query_params['pd']),)).fetchone())
        html = render_validation_app(read_only=settings.deployment_profile == "admin-poc-readonly" and not writable)
        if uploads_enabled:
            html = html.replace('async function loadPD(id){', "async function loadPD(id){if(String(id)!==new URLSearchParams(location.search).get('pd')){location.href='/validation?pd='+id;return;}")
        return HTMLResponse(html)

    @app.get("/api/validation/pds")
    def validation_records():
        with _connect(settings) as connection:
            return list_validation_records(connection)

    @app.get("/api/validation/pds/{pd_id}")
    def validation_record(pd_id: int):
        with _connect(settings) as connection:
            record = get_validation_record(connection, pd_id)
        return record if record is not None else _json({"error": "Not found"}, 404)

    @app.get("/api/validation/pds/{pd_id}/export")
    def validation_export(pd_id: int, request: Request):
        with _connect(settings) as connection:
            export = get_validated_export(connection, pd_id)
        if export is None:
            return _json({"error": "This PD has not been validated"}, 409)
        filename = Path(
            export.get("pd_record", {}).get("source_filename", f"pd-{pd_id}")
        ).stem
        disposition = "inline" if request.query_params.get("view") == "1" else "attachment"
        return JSONResponse(
            export,
            headers={
                "Content-Disposition": (
                    f'{disposition}; filename="{filename}-validated.json"'
                )
            },
        )

    @app.get("/validation/source/{filename:path}")
    def validation_source(filename: str):
        safe_name = Path(filename).name
        if settings.database_url and uploads_enabled:
            with _connect(settings) as connection:
                row = connection.execute('SELECT content FROM pd_source_documents WHERE filename=?', (safe_name,)).fetchone()
            if row:
                return Response(bytes(row['content']), media_type='application/vnd.openxmlformats-officedocument.wordprocessingml.document')
        candidates = (
            settings.database_path.parent / "uploaded-pds" / safe_name,
            Path.cwd() / "samples" / safe_name,
            Path(__file__).resolve().parents[2] / "samples" / safe_name,
        )
        source = next((candidate for candidate in candidates if candidate.is_file()), None)
        if source is None:
            return _json({"error": "Source document not available"}, 404)
        return FileResponse(source, filename=source.name, content_disposition_type="inline")

    @app.put("/api/pds/{pd_id}/draft", include_in_schema=False)
    @app.put("/api/validation/pds/{pd_id}/draft")
    async def validation_save_draft(pd_id: int, request: Request):
        payload = await request.json()
        try:
            with _pd_write_connection(settings, pd_id) as connection:
                save_validation_draft(
                    connection,
                    pd_id,
                    _checked_draft(connection, pd_id, payload),
                    payload.get("section_statuses", {}),
                    payload.get("edited_paths", []),
                )
        except (KeyError, TypeError, ValueError) as error:
            return _json({"error": str(error)}, 400)
        return {"ok": True}

    @app.post("/api/pds/{pd_id}/confirm", include_in_schema=False)
    @app.post("/api/validation/pds/{pd_id}/confirm")
    async def validation_confirm(pd_id: int, request: Request, background_tasks: BackgroundTasks):
        payload = await request.json()
        try:
            with _pd_write_connection(settings, pd_id) as connection:
                errors = confirm_validation(
                    connection,
                    pd_id,
                    _checked_draft(connection, pd_id, payload),
                    payload.get("section_statuses", {}),
                    payload.get("edited_paths", []),
                )
        except (KeyError, TypeError, ValueError) as error:
            return _json({"error": str(error)}, 400)
        if not errors:
            background_tasks.add_task(automatically_prepare_validated_pd, pd_id)
        return _json({"ok": not errors, "errors": errors}, 200 if not errors else 400)

    # The guided workspace and automatic validation task may request the same
    # preparation concurrently. Recheck readiness after acquiring the lock.
    preparation_lock = threading.Lock()

    def prepare_validated_pd(pd_id: int):
        with preparation_lock, _pd_write_connection(settings, pd_id) as connection:
            record = get_validation_record(connection, pd_id)
            if record is None:
                return _json({"error": "Not found"}, 404)
            if record['validation_status'] != 'Validated':
                return _json({'error': 'Validate the PD before preparing similarity evidence'}, 409)
            ready = connection.execute(
                "SELECT 1 FROM embeddings WHERE source_type='pd' AND source_id=? AND model_name=?",
                (str(pd_id), settings.model_name),
            ).fetchone()
            if ready and not pending_framework_embeddings(connection, settings.model_name):
                return {'ok': True, 'summary': {'pd_embeddings': 1, 'framework_embeddings': 0, 'already_prepared': True}}
            summary = prepare_pd_intelligence(connection, pd_id, _embedder(settings.model_name), model_name=settings.model_name)
            return {'ok': True, 'summary': summary}

    def automatically_prepare_validated_pd(pd_id: int):
        try:
            prepare_validated_pd(pd_id)
        except Exception:
            # Validation has already committed. A model failure must not turn a
            # successful human review into a failed validation request.
            LOGGER.exception('Automatic similarity preparation failed for PD %s; retry from its workspace', pd_id)

    @app.post("/api/pds/{pd_id}/prepare-intelligence", include_in_schema=False)
    @app.post("/api/validation/pds/{pd_id}/prepare-intelligence")
    def validation_prepare_intelligence(pd_id: int):
        return prepare_validated_pd(pd_id)

    @app.get("/api/version")
    def version():
        return {"version": APP_VERSION, "model": settings.model_name}

    @app.get("/api/classifications")
    def classifications():
        with _connect(settings) as connection:
            return {"rows": classification_rows(connection)}

    @app.get("/api/classifications/export")
    def classifications_export(request: Request):
        export_format = request.query_params.get("format", "csv").lower()
        with _connect(settings) as connection:
            rows = classification_rows(connection)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        if export_format == "json":
            body = json.dumps(rows, ensure_ascii=False, indent=2).encode("utf-8")
            filename, content_type = f"classification-references-{stamp}.json", "application/json; charset=utf-8"
        else:
            body = _classifications_csv(rows)
            filename, content_type = f"classification-references-{stamp}.csv", "text/csv; charset=utf-8"
        return Response(body, media_type=content_type, headers={"Content-Disposition": f'attachment; filename="{filename}"'})

    @app.get("/api/validation-queue")
    def get_validation_queue():
        with _connect(settings) as connection:
            return {"rows": validation_queue(connection)}

    @app.get("/api/job-family-import-status")
    def get_job_family_import_status():
        with _connect(settings) as connection:
            return job_family_import_status(connection)

    @app.get("/api/activities/master.xlsx")
    def download_activity_master():
        return activity_download(False)

    @app.get("/api/activities/assignments.xlsx")
    def download_activity_assignments():
        return activity_download(True)

    def activity_download(assignments):
        from .activity_exports import export_activity_workbook
        with _connect(settings) as connection:
            content = export_activity_workbook(connection, assignments=assignments)
        kind = 'role-activity-assignments' if assignments else 'activity-master'
        stamp = datetime.now().strftime('%Y%m%d')
        return Response(content,
            media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
            headers={'Content-Disposition': f'attachment; filename="{kind}-{stamp}.xlsx"'})

    @app.get('/admin/imports')
    def import_workspace():
        return HTMLResponse(Path(__file__).with_name('templates').joinpath('imports.html').read_text(encoding='utf-8'))

    @app.get('/api/imports/mapping-template')
    def import_mapping_template():
        from .import_workflows import mapping_template
        return Response(mapping_template(), media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', headers={'Content-Disposition':'attachment; filename="role-mapping-update.xlsx"'})

    @app.post('/api/imports/preview')
    @app.post('/api/imports/apply')
    async def import_workbook_workflow(request: Request):
        from .import_workflows import preview, apply
        from zipfile import BadZipFile
        temporary_path = None
        try:
            payload=await request.json()
            filename,content=_decode_reference_workbook_payload(payload)
            with tempfile.NamedTemporaryFile(suffix='.xlsx',delete=False) as f:
                f.write(content); temporary_path=Path(f.name)
            with hosted_catalogue.writer(settings, _connect) as connection:
                if request.url.path.endswith('/apply'):
                    if payload.get('accept_changes') is not True:
                        raise ValueError('Review and accept the listed changes before applying.')
                    saved_path=_uploaded_job_family_path(settings.database_path,filename)
                    saved_path.write_bytes(content)
                    try:
                        return apply(connection,saved_path,payload.get('mode'),payload.get('token'))
                    except Exception:
                        saved_path.unlink(missing_ok=True)
                        raise
                return preview(connection,temporary_path,payload.get('mode'))
        except (ValueError,KeyError,TypeError,BadZipFile,StopIteration) as error:
            return _json({'error':str(error)},400)
        finally:
            if temporary_path: temporary_path.unlink(missing_ok=True)

    @app.post('/api/imports/prepare')
    def prepare_import_framework():
        from .embeddings import upsert_embeddings
        with preparation_lock, _connect(settings) as connection:
            pending=pending_framework_embeddings(connection,settings.model_name)
            count=upsert_embeddings(connection,pending,_embedder(settings.model_name),model_name=settings.model_name) if pending else 0
        return {'ready':True,'framework_embeddings':count}

    @app.get("/api/reference-data-workbook")
    def download_reference_data_workbook():
        with _connect(settings) as connection:
            content = export_reference_workbook(connection)
        stamp = datetime.now().strftime("%Y%m%d")
        return Response(
            content,
            media_type=(
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            ),
            headers={
                "Content-Disposition": (
                    f'attachment; filename="pd-reference-data-{stamp}.xlsx"'
                )
            },
        )

    @app.post("/api/reference-data-workbook/preview")
    async def preview_reference_data_workbook(request: Request):
        try:
            payload = await request.json()
            filename, content = _decode_reference_workbook_payload(payload)
        except (json.JSONDecodeError, TypeError, ValueError) as error:
            return _json({"error": str(error)}, 400)
        temporary_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                prefix="pd-reference-preview-", suffix=Path(filename).suffix, delete=False
            ) as temporary:
                temporary.write(content)
                temporary_path = Path(temporary.name)
            with _connect(settings) as connection:
                return validate_reference_workbook(connection, temporary_path)
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)

    @app.post("/api/reference-data-workbook/apply")
    async def apply_reference_data_workbook(request: Request):
        return _json({'error':'Use the Imports screen to preview and explicitly accept the full refresh.', 'url':'/admin/imports?mode=refresh'},410)

    @app.get("/api/pds")
    def get_pds(request: Request):
        with _connect(settings) as connection:
            return search_pds(connection, request.query_params.get("q", ""))

    @app.get("/api/pds/{pd_id}/intelligence")
    def pd_intelligence(pd_id: int):
        with _connect(settings) as connection:
            detail = pd_detail(connection, pd_id)
            if detail is None:
                return _json({"error": "Not found"}, 404)
            if not connection.execute("SELECT 1 FROM embeddings WHERE source_type='pd' AND source_id=? AND model_name=?", (str(pd_id),settings.model_name)).fetchone():
                return _json({'error':'No embedding found. Validate the PD and prepare its similarity evidence first.'},409)
            similar = find_similar_roles(connection, pd_id, model_name=settings.model_name, limit=50, reference_only=True)
            suggestions = suggest_mappings_for_pd(connection, pd_id, model_name=settings.model_name)
            scores = framework_similarity_scores_for_pd(connection, pd_id, model_name=settings.model_name)
            assigned = job_family_mappings_for_pd(connection, pd_id)
            similar_json = _similar_json(connection, similar)
        return {"pd": detail, "assigned_mappings": assigned, "similar_roles": similar_json, "mapping_suggestions": _to_jsonable(suggestions), "framework_scores": scores}

    @app.get("/api/search")
    def semantic_search(request: Request):
        query = request.query_params.get("query", "").strip()
        if not query:
            return _json({"error": "Missing query"}, 400)
        with _connect(settings) as connection:
            model = _embedder(settings.model_name)
            roles = search_roles(connection, query, model, model_name=settings.model_name, limit=50)
            suggestions = suggest_mappings_for_query(connection, query, model, model_name=settings.model_name)
            scores = framework_similarity_scores_for_query(connection, query, model, model_name=settings.model_name)
            roles_json = _similar_json(connection, roles)
        return {"query": query, "roles": roles_json, "mapping_suggestions": _to_jsonable(suggestions), "framework_scores": scores}

    @app.post("/api/import-pd")
    async def import_pd(request: Request):
        if settings.database_url:
            if not uploads_enabled:
                return _json({'error': 'Hosted uploads are not configured'}, 503)
            raw = await request.body()
            if len(raw) > 4 * ((hosted_uploads.MAX_BYTES + 2) // 3) + 4096:
                return _json({'error': 'Document exceeds the 20 MB upload limit'}, 413)
            try:
                from starlette.concurrency import run_in_threadpool
                return await run_in_threadpool(hosted_uploads.upload, settings, json.loads(raw), settings.admin_username)
            except (ValueError, TypeError) as error:
                return _json({'error': str(error)}, 400)
        payload = await request.json()
        if not isinstance(payload, dict):
            return _json({"error": "Invalid upload payload"}, 400)
        filename = _safe_docx_filename(str(payload.get("filename") or ""))
        encoded = str(payload.get("content_base64") or "")
        if not encoded:
            return _json({"error": "No file content supplied"}, 400)
        document_path = _uploaded_pd_path(settings.database_path, filename)
        try:
            content=base64.b64decode(encoded,validate=True)
            if not content or len(content)>20*1024*1024:
                raise ValueError('Use a Word file no larger than 20 MB.')
            document_path.write_bytes(content)
            extracted = extract_document(document_path)
        except Exception:
            document_path.unlink(missing_ok=True)
            return _json({'error':'Could not read this Word PD. Use a valid .docx file no larger than 20 MB.'},400)
        with _connect(settings) as connection:
            initialise_database(connection)
            number = str(extracted.get('role_description_fields',{}).get('position_description_no') or '').strip()
            if not re.fullmatch(r'[0-9]{5}-[0-9]{2}',number):
                document_path.unlink(missing_ok=True)
                return _json({'error':'A full PD number (XXXXX-XX) is required. Add it to the Word document before uploading.'},400)
            existing = connection.execute('SELECT id FROM position_descriptions WHERE UPPER(TRIM(position_description_no))=UPPER(?)',(number,)).fetchone()
            if existing:
                document_path.unlink(missing_ok=True)
                return _json({'error':f'PD number {number} already exists. Open its existing workspace instead of uploading again.',
                              'position_description_id':existing['id'],'workspace_url':f'/pd-preparation?pd={existing["id"]}'},409)
            try:
                pd_id = import_document(connection, extracted)
            except (ValueError, sqlite3.IntegrityError) as error:
                document_path.unlink(missing_ok=True)
                return _json({'error':str(error)},409)
            from .pd_preparation import stage_upload
            stage_upload(connection,pd_id,extracted)
            seed_classification_references(connection)
        record = extracted.get("pd_record", {})
        return {"ok": True, "position_description_id": pd_id, "role_title": record.get("role_title", ""), "source_filename": record.get("source_filename", document_path.name), "extraction_status": record.get("extraction_status", ""), "validation_url": f"/validation?pd={pd_id}"}

    @app.post("/api/import-job-family-workbook")
    def legacy_import_job_family_workbook():
        return _json(
            {
                "error": (
                    "This importer has been replaced by the governed reference-data "
                    "download, preview and apply workflow"
                )
            },
            410,
        )

    @app.post("/api/pds/{pd_id}/assign-mappings")
    async def assign_mappings(pd_id: int, request: Request):
        payload = await request.json()
        codes = payload.get("mapping_codes", []) if isinstance(payload, dict) else []
        if not isinstance(codes, list):
            return _json({"error": "mapping_codes must be a list"}, 400)
        rationale = str(payload.get("rationale") or "").strip() if isinstance(payload, dict) else ""
        notes = f"Assigned in Mapping Assistant. Rationale: {rationale}" if rationale else "Assigned in Mapping Assistant"
        with hosted_catalogue.writer(settings, _connect) as connection:
            if not settings.database_url:
                initialise_database(connection)
            try:
                mappings = assign_job_family_mappings(connection, pd_id, codes, validation_notes=notes)
            except KeyError:
                return _json({"error": "PD not found"}, 404)
            except ValueError as exc:
                return _json({"error": str(exc)}, 400)
        return {"ok": True, "mappings": mappings}

    @app.put("/api/classifications")
    async def put_classifications(request: Request):
        payload = await request.json()
        rows = payload.get("rows", []) if isinstance(payload, dict) else []
        with hosted_catalogue.writer(settings, _connect) as connection:
            before = classification_rows(connection)
            _classification_backup_path(settings.database_path).write_text(json.dumps(before, ensure_ascii=False, indent=2), encoding="utf-8")
            updated = update_classification_references(connection, rows)
        return {"updated": updated}

    if settings.admin_login_enabled and settings.deployment_profile=='full':
        from .admin_login import install_login
        install_login(app,settings,_connect,POC_PUBLIC_PATHS|{f'/assets/{name}' for name in ASSET_TYPES})
    return app


app = create_app()


def main() -> int:
    defaults = web_settings()
    parser = argparse.ArgumentParser(description="Run the PD Management ASGI application")
    parser.add_argument("--database", type=Path, default=defaults.database_path)
    parser.add_argument("--model", default=defaults.model_name)
    parser.add_argument("--host", default=defaults.host)
    parser.add_argument("--port", type=int, default=defaults.port)
    parser.add_argument("--environment", default=defaults.environment)
    parser.add_argument("--log-level", default=defaults.log_level)
    parser.add_argument(
        "--deployment-profile",
        choices=("full", "explorer-demo", "admin-poc-readonly"),
        default=defaults.deployment_profile,
    )
    parser.add_argument("--require-data", action="store_true", default=defaults.require_data)
    args = parser.parse_args()
    settings = WebSettings(
        args.database.resolve(),
        args.model,
        args.host,
        args.port,
        args.environment,
        args.log_level,
        args.deployment_profile,
        args.require_data,
        defaults.database_url,
        defaults.admin_username,
        defaults.admin_password,
        defaults.admin_login_enabled,
        defaults.admin_dummy_login,
    )
    configure_logging(settings.log_level)
    uvicorn.run(create_app(settings), host=settings.host, port=settings.port, log_level=settings.log_level.lower(), access_log=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
