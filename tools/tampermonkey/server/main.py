"""Minimal FastAPI server to receive and store Claude conversations."""

import json
import sqlite3
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

DB_PATH = Path(__file__).parent / "conversations.db"


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = get_db()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS conversations (
            uuid TEXT PRIMARY KEY,
            name TEXT,
            created_at TEXT,
            updated_at TEXT,
            data JSON NOT NULL,
            ingested_at TEXT NOT NULL,
            source TEXT,
            total_input_tokens INTEGER,
            total_output_tokens INTEGER
        )
    """)
    # Migrate existing databases that lack new columns
    cursor = conn.execute("PRAGMA table_info(conversations)")
    existing = {row[1] for row in cursor.fetchall()}
    migrations = {
        "source": "ALTER TABLE conversations ADD COLUMN source TEXT",
        "total_input_tokens": "ALTER TABLE conversations ADD COLUMN total_input_tokens INTEGER",
        "total_output_tokens": "ALTER TABLE conversations ADD COLUMN total_output_tokens INTEGER",
    }
    for col, ddl in migrations.items():
        if col not in existing:
            conn.execute(ddl)
    conn.commit()
    conn.close()


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(title="Claude Conversation Store", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["https://claude.ai"],
    allow_methods=["POST", "GET"],
    allow_headers=["*"],
)


@app.post("/conversations")
async def store_conversation(request: Request):
    body = await request.json()
    uuid = body.get("uuid")
    if not uuid:
        return JSONResponse({"error": "missing uuid"}, status_code=400)

    conn = get_db()
    conn.execute(
        """
        INSERT INTO conversations (uuid, name, created_at, updated_at, data, ingested_at)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(uuid) DO UPDATE SET
            name = excluded.name,
            updated_at = excluded.updated_at,
            data = excluded.data,
            ingested_at = excluded.ingested_at
        """,
        (
            uuid,
            body.get("name") or body.get("title"),
            body.get("created_at"),
            body.get("_list_updated_at") or body.get("updated_at"),
            json.dumps(body),
            datetime.now(timezone.utc).isoformat(),
        ),
    )
    conn.commit()
    conn.close()
    return {"status": "ok", "uuid": uuid}


@app.post("/conversations/batch")
async def store_batch(request: Request):
    items = await request.json()
    if not isinstance(items, list):
        return JSONResponse({"error": "expected array"}, status_code=400)

    conn = get_db()
    stored = 0
    for body in items:
        uuid = body.get("uuid")
        if not uuid:
            continue
        conn.execute(
            """
            INSERT INTO conversations (uuid, name, created_at, updated_at, data, ingested_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(uuid) DO UPDATE SET
                name = excluded.name,
                updated_at = excluded.updated_at,
                data = excluded.data,
                ingested_at = excluded.ingested_at
            """,
            (
                uuid,
                body.get("name") or body.get("title"),
                body.get("created_at"),
                body.get("_list_updated_at") or body.get("updated_at"),
                json.dumps(body),
                datetime.now(timezone.utc).isoformat(),
            ),
        )
        stored += 1
    conn.commit()
    conn.close()
    return {"status": "ok", "stored": stored}


@app.get("/conversations")
async def list_conversations():
    conn = get_db()
    rows = conn.execute(
        "SELECT uuid, name, created_at, updated_at, ingested_at FROM conversations ORDER BY updated_at DESC"
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


@app.get("/sync/index")
async def conversation_index():
    """Returns {uuid: updated_at} map for sync diffing."""
    conn = get_db()
    rows = conn.execute("SELECT uuid, updated_at FROM conversations").fetchall()
    conn.close()
    return {r["uuid"]: r["updated_at"] for r in rows}


@app.get("/conversations/{uuid}")
async def get_conversation(uuid: str):
    conn = get_db()
    row = conn.execute(
        "SELECT data FROM conversations WHERE uuid = ?", (uuid,)
    ).fetchone()
    conn.close()
    if not row:
        return JSONResponse({"error": "not found"}, status_code=404)
    return json.loads(row["data"])
