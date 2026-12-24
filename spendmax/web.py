"""Local FastAPI app: the SpendMax UI and its JSON API.

Run with `python -m spendmax`. It binds to 127.0.0.1 only and rejects
requests whose Host isn't local, plus any state-changing request whose
Origin isn't local, so other websites open in your browser can't drive it.
"""

from __future__ import annotations

import argparse
import logging
import sys
import threading
import webbrowser
from pathlib import Path
from typing import Iterator
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from spendmax import categories, db, link
from spendmax.errors import NotFound, UserError
from spendmax.plaid_gateway import PlaidError

log = logging.getLogger("spendmax.web")

LOCAL_HOSTS = ("127.0.0.1", "localhost")
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")
STATIC_DIR = Path(__file__).parent / "static"
PAGES = {"/": "overview.html", "/spending": "spending.html", "/transactions": "transactions.html",
         "/categories": "categories.html", "/rules": "rules.html", "/cards": "cards.html",
         "/rewards": "rewards.html", "/link": "link.html"}

# Pages may load only SpendMax's own files, and no site may embed them. Inline
# scripts are refused, so text from a bank can't run as code. (Inline styles are
# allowed: the charts and layout use them, and they can't run code.)
CONTENT_RULES = {
    "default-src": "'none'", "script-src": "'self'", "style-src": "'self' 'unsafe-inline'", "img-src": "'self'",
    "connect-src": "'self'", "manifest-src": "'self'", "worker-src": "'self'", "base-uri": "'none'",
    "form-action": "'self'", "frame-ancestors": "'none'",
}
# Only the Accounts page loads Plaid Link.
PLAID_RULES = {
    "script-src": "'self' https://cdn.plaid.com/link/v2/stable/link-initialize.js",
    "frame-src": "https://cdn.plaid.com",
    "connect-src": "'self' https://production.plaid.com https://sandbox.plaid.com",
}


def content_policy(path: str) -> str:
    rules = CONTENT_RULES | (PLAID_RULES if path == "/link" else {})
    return "; ".join(f"{name} {value}" for name, value in rules.items())


# --- shared dependencies (used by the route modules) ---------------------

def get_conn(request: Request) -> Iterator:
    conn = db.connect(request.app.state.db_path)
    try:
        yield conn
    finally:
        conn.close()


def get_gateway(request: Request):
    return request.app.state.gateway


def cross_site_reason(request: Request) -> str | None:
    origin = request.headers.get("origin")
    if origin is not None and urlparse(origin).hostname not in LOCAL_HOSTS:
        return "cross-origin request refused"
    if request.headers.get("sec-fetch-site") == "cross-site":
        return "cross-site request refused"
    return None


# --- link routes ---------------------------------------------------------

class ExchangeRequest(BaseModel):
    public_token: str = Field(min_length=1, max_length=200)


link_router = APIRouter(prefix="/api")


@link_router.post("/link-token")
def link_token(gateway=Depends(get_gateway)) -> dict:
    return {"link_token": gateway.create_link_token()}


@link_router.post("/exchange")
def exchange(body: ExchangeRequest, conn=Depends(get_conn), gateway=Depends(get_gateway)) -> dict:
    item = link.save_item(conn, gateway, body.public_token)
    return {"item": _item_json(item)}


@link_router.get("/items")
def items(conn=Depends(get_conn)) -> dict:
    return {"items": [_item_json(i) for i in link.list_items(conn)]}


@link_router.post("/items/{item_id}/link-token")
def update_link_token(item_id: int, conn=Depends(get_conn), gateway=Depends(get_gateway)) -> dict:
    return {"link_token": link.update_mode_token(conn, gateway, item_id)}


@link_router.delete("/items/{item_id}")
def delete_item(item_id: int, conn=Depends(get_conn), gateway=Depends(get_gateway)) -> dict:
    link.remove_item(conn, gateway, item_id)
    return {"ok": True}


def _item_json(item: link.LinkedItem) -> dict:
    return {"id": item.id, "institution_name": item.institution_name, "accounts": item.account_names,
            "last_synced_at": item.last_synced_at, "last_sync_error": item.last_sync_error}


# --- app -----------------------------------------------------------------

def create_app(gateway, db_path: str | Path, plaid_env: str = "sandbox") -> FastAPI:
    from spendmax.routes_overview import router as overview_router
    from spendmax.routes_rewards import router as rewards_router
    from spendmax.routes_rules import router as rules_router
    from spendmax.routes_spending import router as spending_router

    conn = db.init_db(db_path)
    try:
        db.bind_environment(conn, plaid_env)
        with db.transaction(conn):
            categories.ensure_payment_buckets(conn)
    finally:
        conn.close()

    app = FastAPI(title="SpendMax", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.gateway = gateway
    app.state.db_path = db_path
    app.state.plaid_env = plaid_env

    @app.get("/api/status")
    def status() -> dict:
        return {"plaid_env": plaid_env}

    @app.middleware("http")
    async def refuse_cross_site_writes(request: Request, call_next):
        if request.method not in SAFE_METHODS and (reason := cross_site_reason(request)):
            return JSONResponse({"detail": reason}, status_code=403)
        return await call_next(request)

    @app.middleware("http")
    async def set_headers(request: Request, call_next):
        """Pages and scripts are rechecked on every load, so an update never mixes
        old and new files. API responses hold financial data: never stored."""
        response = await call_next(request)
        is_api = request.url.path.startswith("/api/")
        response.headers["Cache-Control"] = "no-store" if is_api else "no-cache"
        response.headers["Content-Security-Policy"] = content_policy(request.url.path)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "same-origin"
        return response

    # Added last so it runs first: unknown Host headers never reach a route.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(LOCAL_HOSTS))

    @app.exception_handler(PlaidError)
    def plaid_error(_: Request, err: PlaidError) -> JSONResponse:
        log.warning("%s", err)  # code, type and request_id only
        return JSONResponse({"error": err.code}, status_code=502)

    @app.exception_handler(UserError)
    def user_error(_: Request, err: UserError) -> JSONResponse:
        return JSONResponse({"error": str(err)}, status_code=400)

    @app.exception_handler(NotFound)
    def not_found(_: Request, err: NotFound) -> JSONResponse:
        return JSONResponse({"error": f"not found: {err}"}, status_code=404)

    # At the root, because a service worker only covers pages below its own path.
    app.add_api_route("/sw.js", _page("sw.js"), methods=["GET"], include_in_schema=False)
    for path, filename in PAGES.items():
        app.add_api_route(path, _page(filename), methods=["GET"], include_in_schema=False)
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    app.include_router(link_router)
    app.include_router(overview_router)
    app.include_router(spending_router)
    app.include_router(rewards_router)
    app.include_router(rules_router)
    return app


def _page(filename: str):
    def serve() -> FileResponse:
        return FileResponse(STATIC_DIR / filename)
    return serve


def main(argv: list[str] | None = None) -> None:
    import uvicorn

    from spendmax.config import ConfigError, env_file_warning, load_config
    from spendmax.plaid_gateway import PlaidGateway

    parser = argparse.ArgumentParser(prog="python -m spendmax", description="Run the SpendMax local web UI.")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--no-browser", action="store_true", help="don't open the app in your browser")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO)
    try:
        cfg = load_config()
        path = db.db_path_for(cfg.plaid_env)
        app = create_app(PlaidGateway.from_config(cfg), path, cfg.plaid_env)
    except (ConfigError, db.EnvironmentMismatch) as err:
        sys.exit(f"SpendMax can't start: {err}")
    if warning := env_file_warning():
        print(warning)
    url = f"http://127.0.0.1:{args.port}/"
    print(f"SpendMax ({cfg.plaid_env}, {path}) on {url}")
    if not args.no_browser:
        # Daemon: if the server can't start (say, port in use), nothing opens.
        timer = threading.Timer(1.5, webbrowser.open, args=[url])
        timer.daemon = True
        timer.start()
    uvicorn.run(app, host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
