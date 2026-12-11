"""Serve the historical taxi pickup-count benchmark variants."""

from contextlib import asynccontextmanager
from datetime import datetime, timedelta
import os
from time import perf_counter
from typing import Literal

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from psycopg import sql
from psycopg_pool import ConnectionPool, PoolTimeout
from starlette.types import ASGIApp, Receive, Scope, Send


Variant = Literal["A", "B", "C", "D"]
SCHEMAS: dict[Variant, str] = {
    "A": "taxi_single",
    "B": "taxi_single",
    "C": "taxi_composite",
    "D": "taxi_composite",
}
DEFAULT_DSN = "dbname=taxi_lab"
MAX_HEATMAP_INFLIGHT = 32


class HeatmapAdmissionLimit:
    """Bound outstanding work before it can queue for a synchronous handler."""

    def __init__(self, app: ASGIApp, limit: int):
        self.app = app
        self.limit = limit
        self.inflight = 0

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not scope["path"].startswith("/heatmap/"):
            await self.app(scope, receive, send)
            return
        if self.inflight >= self.limit:
            response = JSONResponse({"detail": "Heatmap concurrency limit exceeded"}, status_code=503)
            await response(scope, receive, send)
            return

        # The check and increment run together on this worker's event loop.
        self.inflight += 1
        try:
            await self.app(scope, receive, send)
        finally:
            self.inflight -= 1


def parse_heatmap_request(
    start: str, end: str, zones: str
) -> tuple[datetime, datetime, list[int]]:
    if any(len(value) < 16 or value[10] not in ("T", " ") for value in (start, end)):
        raise ValueError("start and end must be ISO local date-times")
    start_at, end_at = datetime.fromisoformat(start), datetime.fromisoformat(end)
    if start_at.tzinfo is not None or end_at.tzinfo is not None:
        raise ValueError("Use local New York time without a timezone suffix")
    if not timedelta(0) < end_at - start_at <= timedelta(hours=24):
        raise ValueError("The time window must be greater than zero and at most 24 hours")

    parts = zones.split(",")
    if len(parts) != 12:
        raise ValueError("Provide exactly 12 distinct zone IDs")
    try:
        zone_ids = [int(part) for part in parts]
    except ValueError as error:
        raise ValueError("Zone IDs must be integers") from error
    if len(set(zone_ids)) != 12 or any(zone < 1 or zone > 2**31 - 1 for zone in zone_ids):
        raise ValueError("Provide exactly 12 distinct positive 32-bit zone IDs")
    return start_at, end_at, zone_ids


def count_statements(
    variant: Variant, start: datetime, end: datetime, zones: list[int]
) -> list[tuple[sql.Composed, tuple]]:
    table = sql.Identifier(SCHEMAS[variant], "trips")
    if variant in ("A", "C"):
        statement = sql.SQL(
            """SELECT %s::integer AS zone_id, count(*)
               FROM {}
               WHERE zone_id = %s AND pickup_at >= %s AND pickup_at < %s"""
        ).format(table)
        return [(statement, (zone, zone, start, end)) for zone in zones]

    statement = sql.SQL(
        """SELECT zone_id, count(*)
           FROM {}
           WHERE zone_id = ANY(%s::integer[]) AND pickup_at >= %s AND pickup_at < %s
           GROUP BY zone_id"""
    ).format(table)
    return [(statement, (zones, start, end))]


@asynccontextmanager
async def lifespan(app: FastAPI):
    pool_size = int(os.environ.get("TAXI_POOL_SIZE", "8"))
    pool = ConnectionPool(
        conninfo=os.environ.get("TAXI_DSN", DEFAULT_DSN),
        min_size=pool_size,
        max_size=pool_size,
        timeout=2.0,
        kwargs={"autocommit": True, "prepare_threshold": None},
        open=False,
    )
    try:
        pool.open(wait=True)
        app.state.pool = pool
        yield
    finally:
        pool.close()


app = FastAPI(lifespan=lifespan)
app.add_middleware(HeatmapAdmissionLimit, limit=MAX_HEATMAP_INFLIGHT)


@app.get("/health")
def health(request: Request) -> dict[str, str]:
    try:
        with request.app.state.pool.connection() as connection:
            connection.execute("SELECT 1")
    except PoolTimeout as error:
        raise HTTPException(status_code=503, detail="Database pool timeout") from error
    return {"status": "ok"}


@app.get("/heatmap/{variant}")
def heatmap(
    variant: Variant, start: str, end: str, zones: str, request: Request, response: Response
) -> dict[str, list[dict[str, int]]]:
    try:
        start_at, end_at, zone_ids = parse_heatmap_request(start, end, zones)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error

    statements = count_statements(variant, start_at, end_at, zone_ids)
    pool_start = perf_counter()
    try:
        with request.app.state.pool.connection() as connection:
            sql_start = perf_counter()
            counts = {}
            for query, params in statements:
                counts.update(connection.execute(query, params).fetchall())
            sql_ms = (perf_counter() - sql_start) * 1000
    except PoolTimeout as error:
        raise HTTPException(status_code=503, detail="Database pool timeout") from error

    response.headers["x-sql-count"] = str(len(statements))
    response.headers["x-sql-ms"] = f"{sql_ms:.3f}"
    response.headers["x-pool-wait-ms"] = f"{(sql_start - pool_start) * 1000:.3f}"
    return {"counts": [{"zone_id": zone, "count": counts.get(zone, 0)} for zone in zone_ids]}
