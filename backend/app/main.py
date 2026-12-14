"""KOTU ReturnDesk API - application entry point."""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .config import settings
from .db import close_pool, init_pool, wait_for_database
from .errors import install_error_handlers
from .migrate import run_migrations
from .routers import auth, customer, health, staff, webhooks
from .seed import run_seed

logging.basicConfig(
    level=getattr(logging, settings.log_level, logging.INFO),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("returndesk")


@asynccontextmanager
async def lifespan(_: FastAPI):
    # Boot sequence: wait for Postgres -> migrate -> open pool -> seed.
    wait_for_database()
    run_migrations()
    init_pool()
    run_seed()
    log.info("ReturnDesk API ready (APP_ENV=%s)", settings.app_env)
    yield
    close_pool()


app = FastAPI(
    title="KOTU ReturnDesk API",
    version="1.0.0",
    description="Returns system for KOTU's online uniform store. See API_CONTRACT.md.",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "Idempotency-Key"],
)

install_error_handlers(app)

for module in (health, webhooks, auth, customer, staff):
    app.include_router(module.router, prefix="/api")

