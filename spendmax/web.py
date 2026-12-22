"""Local FastAPI app hosting the Plaid Link page.

Run with `python -m spendmax.web`. It binds to 127.0.0.1 only and rejects
requests whose Host or Origin isn't local, so other websites open in your
browser can't drive it.
"""

from __future__ import annotations

import argparse
import logging
from pathlib import Path
from typing import Iterator
from urllib.parse import urlparse

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from spendmax import db, link
from spendmax.config import load_config
from spendmax.plaid_gateway import PlaidError, PlaidGateway

log = logging.getLogger("spendmax.web")

LOCAL_HOSTS = ("127.0.0.1", "localhost")
STATIC_DIR = Path(__file__).parent / "static"


class ExchangeRequest(BaseModel):
    public_token: str = Field(min_length=1, max_length=200)


def require_local_origin(request: Request) -> None:
    """Block cross-site POSTs: browsers always send Origin on them."""
    origin = request.headers.get("origin")
    if origin is not None and urlparse(origin).hostname not in LOCAL_HOSTS:
        raise HTTPException(status_code=403, detail="cross-origin request refused")
    if request.headers.get("sec-fetch-site") == "cross-site":
        raise HTTPException(status_code=403, detail="cross-site request refused")


def create_app(gateway, db_path: str | Path) -> FastAPI:
    db.init_db(db_path).close()

    app = FastAPI(title="SpendMax", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(LOCAL_HOSTS))

    def get_conn() -> Iterator:
        conn = db.connect(db_path)
        try:
            yield conn
        finally:
            conn.close()

    @app.exception_handler(PlaidError)
    def plaid_error(_: Request, err: PlaidError) -> JSONResponse:
        log.warning("%s", err)  # code, type and request_id only
        return JSONResponse({"error": err.code}, status_code=502)

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.post("/api/link-token", dependencies=[Depends(require_local_origin)])
    def link_token() -> dict:
        return {"link_token": gateway.create_link_token()}

    @app.post("/api/exchange", dependencies=[Depends(require_local_origin)])
    def exchange(body: ExchangeRequest, conn=Depends(get_conn)) -> dict:
        item = link.save_item(conn, gateway, body.public_token)
        return {"item": _item_json(item)}

    @app.get("/api/items")
    def items(conn=Depends(get_conn)) -> dict:
        return {"items": [_item_json(i) for i in link.list_items(conn)]}

    return app


def _item_json(item: link.LinkedItem) -> dict:
    return {
        "id": item.id,
        "institution_name": item.institution_name,
        "accounts": item.account_names,
    }


def main() -> None:
    import os

    import uvicorn

    parser = argparse.ArgumentParser(description="Run the SpendMax local web UI.")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO)
    cfg = load_config()
    app = create_app(
        PlaidGateway.from_config(cfg),
        os.environ.get("SPENDMAX_DB", db.DEFAULT_DB_PATH),
    )
    print(f"SpendMax ({cfg.plaid_env}) on http://127.0.0.1:{args.port}")
    uvicorn.run(app, host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
