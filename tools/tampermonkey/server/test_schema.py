"""Test that the conversations table has the expected schema."""

import sqlite3
from pathlib import Path


def get_column_names(db_path: str) -> list[str]:
    conn = sqlite3.connect(db_path)
    cursor = conn.execute("PRAGMA table_info(conversations)")
    columns = [row[1] for row in cursor.fetchall()]
    conn.close()
    return columns


def test_schema_has_new_columns(tmp_path):
    """Schema must include source, total_input_tokens, total_output_tokens."""
    import importlib.util

    db_path = tmp_path / "test.db"

    spec = importlib.util.spec_from_file_location(
        "main", Path(__file__).parent / "main.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.DB_PATH = db_path

    mod.init_db()

    columns = get_column_names(str(db_path))
    assert "source" in columns
    assert "total_input_tokens" in columns
    assert "total_output_tokens" in columns


def test_schema_migration_from_old(tmp_path):
    """Adding columns to an existing DB without them must work."""
    db_path = tmp_path / "test.db"

    # Create old schema
    conn = sqlite3.connect(str(db_path))
    conn.execute("""
        CREATE TABLE conversations (
            uuid TEXT PRIMARY KEY,
            name TEXT,
            created_at TEXT,
            updated_at TEXT,
            data JSON NOT NULL,
            ingested_at TEXT NOT NULL
        )
    """)
    conn.execute(
        "INSERT INTO conversations VALUES (?, ?, ?, ?, ?, ?)",
        ("test-uuid", "test", "2026-01-01", "2026-01-01", "{}", "2026-01-01"),
    )
    conn.commit()
    conn.close()

    # Load main.py and run init_db against existing DB
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "main", Path(__file__).parent / "main.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.DB_PATH = db_path
    mod.init_db()

    columns = get_column_names(str(db_path))
    assert "source" in columns
    assert "total_input_tokens" in columns
    assert "total_output_tokens" in columns

    # Existing data still there
    conn = sqlite3.connect(str(db_path))
    row = conn.execute("SELECT uuid FROM conversations").fetchone()
    assert row[0] == "test-uuid"
    conn.close()
