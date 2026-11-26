"""Persistence: case store and a tamper-evident, append-only audit log (SQLite)."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from datetime import datetime, timezone

from .models import Case
from .security import PiiVault


class Database:
    def __init__(self, path: str = ":memory:"):
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.lock = threading.Lock()
        with self.lock:
            self.conn.executescript("""
            CREATE TABLE IF NOT EXISTS cases (id TEXT PRIMARY KEY, stage TEXT, body TEXT, updated_at TEXT);
            CREATE TABLE IF NOT EXISTS audit (
              seq INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, case_id TEXT, actor TEXT,
              action TEXT, payload TEXT, prev_hash TEXT, hash TEXT);
            """)


class CaseStore:
    def __init__(self, db: Database):
        self.db = db

    def save(self, case: Case) -> None:
        with self.db.lock:
            self.db.conn.execute("REPLACE INTO cases VALUES (?,?,?,?)",
                                 (case.id, case.stage.value, case.model_dump_json(), case.updated_at.isoformat()))
            self.db.conn.commit()

    def get(self, case_id: str) -> Case | None:
        with self.db.lock:
            row = self.db.conn.execute("SELECT body FROM cases WHERE id=?", (case_id,)).fetchone()
        return Case.model_validate_json(row[0]) if row else None

    def all(self, stage: str | None = None) -> list[Case]:
        q, args = "SELECT body FROM cases", ()
        if stage:
            q, args = q + " WHERE stage=?", (stage,)
        with self.db.lock:
            rows = self.db.conn.execute(q + " ORDER BY updated_at DESC", args).fetchall()
        return [Case.model_validate_json(r[0]) for r in rows]


class AuditLog:
    """Each entry hashes the previous one, so any edit or deletion breaks the chain."""

    GENESIS = "0" * 64

    def __init__(self, db: Database, vault: PiiVault):
        self.db, self.vault = db, vault

    def append(self, case_id: str, actor: str, action: str, payload: dict) -> str:
        body = self.vault.redact(json.dumps(payload, sort_keys=True, default=str))
        at = datetime.now(timezone.utc).isoformat()
        with self.db.lock:
            row = self.db.conn.execute("SELECT hash FROM audit ORDER BY seq DESC LIMIT 1").fetchone()
            prev = row[0] if row else self.GENESIS
            h = hashlib.sha256(f"{prev}|{at}|{case_id}|{actor}|{action}|{body}".encode()).hexdigest()
            self.db.conn.execute("INSERT INTO audit (at,case_id,actor,action,payload,prev_hash,hash) "
                                 "VALUES (?,?,?,?,?,?,?)", (at, case_id, actor, action, body, prev, h))
            self.db.conn.commit()
        return h

    def entries(self, case_id: str | None = None) -> list[dict]:
        q, args = "SELECT seq,at,case_id,actor,action,payload,hash FROM audit", ()
        if case_id:
            q, args = q + " WHERE case_id=?", (case_id,)
        with self.db.lock:
            rows = self.db.conn.execute(q + " ORDER BY seq", args).fetchall()
        return [dict(zip(["seq", "at", "case_id", "actor", "action", "payload", "hash"], r)) for r in rows]

    def verify(self) -> dict:
        prev = self.GENESIS
        with self.db.lock:
            rows = self.db.conn.execute(
                "SELECT seq,at,case_id,actor,action,payload,prev_hash,hash FROM audit ORDER BY seq").fetchall()
        for seq, at, cid, actor, action, body, prev_hash, h in rows:
            expect = hashlib.sha256(f"{prev}|{at}|{cid}|{actor}|{action}|{body}".encode()).hexdigest()
            if prev_hash != prev or h != expect:
                return {"ok": False, "broken_at_seq": seq, "entries": len(rows)}
            prev = h
        return {"ok": True, "entries": len(rows)}
