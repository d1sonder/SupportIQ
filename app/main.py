from contextlib import asynccontextmanager
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, FastAPI, Path, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException

from app import auth, knowledge
from app.config import OPERATOR, settings
from app.db import Session
from app.schemas import CATEGORIES, PRIORITIES, STATES, Change, Create, Filters, Reply, Version
from app.services import analysis
from app.services import tickets as svc


@asynccontextmanager
async def lifespan(app: FastAPI):
    auth.revoke_admin_sessions()
    yield


app = FastAPI(
    title="SupportIQ · Орбита",
    openapi_url=None,
    docs_url=None,
    redoc_url=None,
    version="1.1",
    lifespan=lifespan,
)
api = APIRouter(prefix="/api/v1", dependencies=[Depends(auth.require_admin)])
desk = APIRouter(dependencies=[Depends(auth.require_admin)], include_in_schema=False)
app.mount("/static", StaticFiles(directory="app/web/static"))
web = Jinja2Templates(directory="app/web/templates")
web.env.globals.update(
    mode=settings.ai_mode,
    operator=OPERATOR,
    categories=CATEGORIES,
    priorities=PRIORITIES,
    states=STATES,
)
ID = Annotated[int, Path(gt=0, le=2147483647, examples=[1042])]


def error(request, status, message, code):
    return JSONResponse(
        {"code": code, "message": message, "request_id": request.state.rid}, status_code=status
    )


@app.middleware("http")
async def boundary(request: Request, call_next):
    request.state.rid = uuid4().hex
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        origin = request.headers.get("origin")
        if origin and (
            origin != str(request.base_url).rstrip("/")
            or request.url.hostname not in ("localhost", "127.0.0.1")
        ):
            return error(request, 403, "Источник запроса запрещён.", "origin")
        if request.headers.get("content-type", "").split(";")[0] != "application/json":
            return error(request, 415, "Требуется JSON.", "media")
    response = await call_next(request)
    response.headers["X-Request-ID"] = request.state.rid
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Frame-Options"] = "DENY"
    return response


@app.exception_handler(svc.Problem)
def problem(request, exc):
    if not request.url.path.startswith("/api/") and request.url.path != "/openapi.json":
        if exc.status == 401:
            return RedirectResponse("/login", status_code=303)
        if exc.status == 403:
            return RedirectResponse("/" if request.url.path == "/support" else "/support", 303)
    return error(request, exc.status, exc.message, exc.code)


@app.exception_handler(RequestValidationError)
def invalid(request, exc):
    return error(request, 422, "Проверьте значения и длину полей.", "validation")


@app.exception_handler(HTTPException)
def missing(request, exc):
    return error(request, exc.status_code, "Адрес или метод недоступен.", "http_error")


@app.exception_handler(SQLAlchemyError)
def unavailable(request, exc):
    return error(request, 503, "База данных недоступна.", "database")


@app.get("/login", include_in_schema=False)
@app.get("/register", include_in_schema=False)
def sign_in(request: Request, username: str | None = Depends(auth.current_user)):
    if username:
        return RedirectResponse(auth.landing(username), 303)
    return web.TemplateResponse(
        request, "login.html", {"register": request.url.path == "/register"}
    )


@app.get("/support", include_in_schema=False)
def contact(request: Request, username: str = Depends(auth.require_sender)):
    return web.TemplateResponse(request, "contact.html", {"username": username})


@desk.get("/openapi.json")
def schema():
    return app.openapi()


@desk.get("/docs")
def swagger():
    return get_swagger_ui_html(
        openapi_url="/openapi.json",
        title="SupportIQ API",
        swagger_js_url="/static/swagger/swagger-ui-bundle.js",
        swagger_css_url="/static/swagger/swagger-ui.css",
        swagger_ui_parameters={"validatorUrl": None},
        swagger_favicon_url="/static/logo.svg",
    )


@app.get("/health/live", summary="Проверка процесса")
def live():
    """GET /health/live"""
    return {"ok": True}


@app.get("/health/ready", summary="Готовность БД")
def ready():
    """GET /health/ready"""
    with Session() as db:
        db.execute(text("SELECT 1 FROM tickets LIMIT 1"))
    return {"ok": True}


@api.post("/tickets", status_code=201, summary="Создать заявку")
def create_ticket(data: Create):
    """POST /api/v1/tickets с темой и описанием из примера."""
    return svc.create(data)


@api.get("/tickets", summary="Найти заявки")
def tickets(filters: Annotated[Filters, Query()]):
    """GET /api/v1/tickets?q=401&page=1"""
    return svc.queue(filters)


@api.get("/tickets/{ticket_id}", summary="Открыть карточку")
def ticket(ticket_id: ID):
    """GET /api/v1/tickets/1042"""
    return svc.card(ticket_id)


@api.patch("/tickets/{ticket_id}", summary="Изменить атрибуты или статус")
def patch(ticket_id: ID, data: Change):
    """PATCH /api/v1/tickets/1042 с {"version":1,"status":"in_progress"}"""
    return svc.change(ticket_id, data)


@api.get("/tickets/{ticket_id}/events", summary="Прочитать историю")
def events(ticket_id: ID):
    """GET /api/v1/tickets/1042/events"""
    return svc.card(ticket_id)["events"]


@api.post("/tickets/{ticket_id}/replies", summary="Сохранить ответ вручную")
def reply(ticket_id: ID, data: Reply):
    """POST /api/v1/tickets/1042/replies с текущей версией и текстом."""
    return svc.manual(ticket_id, data.version, data.reply)


@desk.get("/")
def home(request: Request, filters: Annotated[Filters, Query()]):
    return web.TemplateResponse(
        request, "queue.html", dict(nav="queue", f=filters, **svc.queue(filters))
    )


@desk.get("/tickets/{ticket_id}")
def detail(request: Request, ticket_id: ID, back: str = "/"):
    if not back.startswith("/?"):
        back = "/"
    return web.TemplateResponse(
        request, "analysis.html", dict(nav="queue", t=svc.card(ticket_id), back=back)
    )


@api.post("/tickets/{ticket_id}/analyses", summary="Запустить анализ")
def start(ticket_id: ID, data: Version):
    """POST /api/v1/tickets/1042/analyses с {"version":1}"""
    return analysis.analyze(ticket_id, data.version)


@api.post("/tickets/{ticket_id}/analyses/expire", summary="Прервать зависший анализ по таймауту")
def expire(ticket_id: ID, data: Version):
    """POST /api/v1/tickets/1042/analyses/expire с {"version":2}"""
    return analysis.expire(ticket_id, data.version)


@api.get("/tickets/{ticket_id}/analyses", summary="Список анализов и решений")
def attempts(ticket_id: ID):
    """GET /api/v1/tickets/1042/analyses"""
    return svc.card(ticket_id)["analyses"]


@api.post("/tickets/{ticket_id}/analyses/{run_id}/review", summary="Проверить предложение")
def review(ticket_id: ID, run_id: ID, data: analysis.Review):
    """POST /api/v1/tickets/1042/analyses/13/review с {"version":3,"action":"accept"}"""
    return analysis.review(ticket_id, run_id, data)


@api.get("/knowledge/search", summary="Поиск по тексту")
def search(q: str = Query(min_length=1, max_length=500, examples=["401"])):
    """GET /api/v1/knowledge/search?q=401"""
    return knowledge.search(q)


@api.get("/knowledge/chunks/{cid}", summary="Открыть разрешённый раздел")
def chunk(cid: str):
    """GET /api/v1/knowledge/chunks/auth-v42-s32"""
    return knowledge.chunk(cid)


@desk.get("/knowledge")
def kb(request: Request, q: str = Query("", max_length=500), selected: str = ""):
    hits = knowledge.search(q) if q else knowledge.catalog()
    current = knowledge.chunk(selected) if selected else (hits[0] if hits else None)
    return web.TemplateResponse(
        request, "knowledge.html", dict(nav="kb", q=q, hits=hits, current=current)
    )


@api.get("/metrics/summary", summary="Показатели работы за период")
def metrics(days: int = Query(30, ge=1, le=365)):
    """GET /api/v1/metrics/summary?days=30"""
    from app.services.metrics import summary

    return summary(days)


@desk.get("/metrics")
def dashboard(request: Request, days: int = Query(30, ge=1, le=365)):
    return web.TemplateResponse(request, "metrics.html", dict(nav="metrics", m=metrics(days)))


app.include_router(auth.router)
app.include_router(api)
app.include_router(desk)
