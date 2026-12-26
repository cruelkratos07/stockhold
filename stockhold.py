"""Single-node checkout holds. Times are UTC Unix seconds."""
import sqlite3
import time
from contextlib import closing, contextmanager
from typing import Annotated
from uuid import uuid4

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    sku: str = Field(pattern=r"^[A-Z0-9-]{1,48}$")
    units: int = Field(ge=1, le=10000)
    ttl: int = Field(default=300, ge=1, le=3600)


def create_app(path="stock.db", clock=time.time):
    api = FastAPI(title="Stockhold", version="1.0.0")
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS stock (
                sku TEXT PRIMARY KEY, capacity INTEGER NOT NULL CHECK(capacity >= 0)
            );
            INSERT OR IGNORE INTO stock VALUES ('TEA', 10), ('MUG', 3);
            CREATE TABLE IF NOT EXISTS holds (
                id TEXT PRIMARY KEY, token TEXT UNIQUE NOT NULL,
                sku TEXT NOT NULL REFERENCES stock, units INTEGER NOT NULL CHECK(units > 0),
                ttl INTEGER NOT NULL, deadline REAL NOT NULL,
                state TEXT NOT NULL CHECK(state IN ('held','sold','released','expired'))
            );
            CREATE INDEX IF NOT EXISTS allocation ON holds(sku, state);
            CREATE INDEX IF NOT EXISTS expiry ON holds(deadline) WHERE state='held';
        """)

    @contextmanager
    def transaction(*, write=False):
        with closing(sqlite3.connect(path, timeout=5)) as db, db:
            db.row_factory = sqlite3.Row
            if not write:
                yield db, clock()
                return
            db.execute("PRAGMA foreign_keys=ON")
            # Serialize the availability check and insert across worker processes.
            try:
                db.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as exc:
                if exc.sqlite_errorcode == sqlite3.SQLITE_BUSY:
                    raise HTTPException(503, "Retry later", headers={"Retry-After": "1"}) from exc
                raise
            now = clock()
            db.execute("UPDATE holds SET state='expired' WHERE state='held' AND deadline<=?", (now,))
            yield db, now

    def balance(db, sku, now):
        row = db.execute("""
            SELECT s.capacity,
                COALESCE(SUM(h.units) FILTER (WHERE h.state='held' AND h.deadline>?),0) AS held,
                COALESCE(SUM(h.units) FILTER (WHERE h.state='sold'),0) AS sold
            FROM stock s LEFT JOIN holds h ON s.sku=h.sku AND h.state IN ('held','sold')
            WHERE s.sku=? GROUP BY s.sku
        """, (now, sku)).fetchone()
        if not row:
            raise HTTPException(404, "Unknown SKU")
        return dict(row, available=row["capacity"] - row["held"] - row["sold"])

    def lookup(db, hold_id):
        row = db.execute("SELECT id,sku,units,deadline,state FROM holds WHERE id=?", (hold_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Unknown hold")
        return dict(row)

    @api.get("/stock/{sku}")
    def stock(sku: str):
        with transaction() as (db, now):
            return balance(db, sku, now)

    @api.post("/holds")
    def reserve(body: Request, key: Annotated[str, Header(alias="Idempotency-Key", pattern=r"^[a-zA-Z0-9_-]{1,100}$")]):
        with transaction(write=True) as (db, now):
            prior = db.execute("SELECT id,sku,units,ttl FROM holds WHERE token=?", (key,)).fetchone()
            if prior:
                if tuple(prior)[1:] != (body.sku, body.units, body.ttl):
                    raise HTTPException(409, "Key already used for a different request")
                return lookup(db, prior["id"])
            if balance(db, body.sku, now)["available"] < body.units:
                raise HTTPException(409, "Insufficient stock")
            uid = uuid4().hex
            db.execute("INSERT INTO holds VALUES (?,?,?,?,?,?,'held')",
                       (uid, key, body.sku, body.units, body.ttl, now + body.ttl))
            return lookup(db, uid)

    @api.get("/holds/{hold_id}")
    def status(hold_id: str):
        with transaction() as (db, now):
            hold = lookup(db, hold_id)
            if hold["state"] == "held" and hold["deadline"] <= now:
                hold["state"] = "expired"
            return hold

    def transition(hold_id, target):
        with transaction(write=True) as (db, _):
            hold = lookup(db, hold_id)
            current = hold["state"]
            if current == "held":
                db.execute("UPDATE holds SET state=? WHERE id=?", (target, hold_id))
            elif current != target:
                raise HTTPException(409, f"Hold already {current}")
            return dict(hold, state=target)

    @api.post("/holds/{hold_id}/confirm")
    def confirm(hold_id: str):
        return transition(hold_id, "sold")

    @api.post("/holds/{hold_id}/release")
    def release(hold_id: str):
        return transition(hold_id, "released")

    return api
