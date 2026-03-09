"""Test convert.py markdown generation with timestamps, source tags, and subagent linking."""

import json
import sqlite3
from pathlib import Path
import importlib.util


def load_convert():
    spec = importlib.util.spec_from_file_location(
        "convert", Path(__file__).parent / "convert.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def make_conversation_data(
    name="Test Conv",
    uuid="aaaa-bbbb",
    model="claude-opus-4-6",
    created_at="2026-03-09T10:00:00.000Z",
    updated_at="2026-03-09T10:05:00.000Z",
    messages=None,
    source_type=None,
    parent_session=None,
    subagents=None,
    agent_type=None,
):
    data = {
        "name": name,
        "uuid": uuid,
        "model": model,
        "created_at": created_at,
        "updated_at": updated_at,
        "project": {"name": "workspace"},
        "is_starred": False,
        "chat_messages": messages or [],
    }
    if source_type:
        data["source"] = source_type
    if parent_session:
        data["parent_session"] = parent_session
    if subagents:
        data["subagents"] = subagents
    if agent_type:
        data["agent_type"] = agent_type
    return data


def test_exchange_timestamp_rendered():
    """When chat_messages have timestamps, exchange headings include them."""
    mod = load_convert()
    data = make_conversation_data(messages=[
        {
            "sender": "human",
            "timestamp": "2026-03-09T10:00:00.000Z",
            "content": [{"type": "text", "text": "Hello"}],
        },
        {
            "sender": "assistant",
            "timestamp": "2026-03-09T10:00:05.000Z",
            "content": [{"type": "text", "text": "Hi there"}],
        },
    ])
    md = mod.convert_conversation(data)
    assert "## Exchange 1 \u2014 2026-03-09 10:00" in md


def test_exchange_no_timestamp():
    """When chat_messages lack timestamps, exchange headings are plain."""
    mod = load_convert()
    data = make_conversation_data(messages=[
        {
            "sender": "human",
            "content": [{"type": "text", "text": "Hello"}],
        },
        {
            "sender": "assistant",
            "content": [{"type": "text", "text": "Hi there"}],
        },
    ])
    md = mod.convert_conversation(data)
    assert "## Exchange 1\n" in md
    # Should NOT have em-dash in the exchange line
    lines = md.split("\n")
    exchange_line = [l for l in lines if l.startswith("## Exchange 1")][0]
    assert "\u2014" not in exchange_line


def test_source_tag_claude_code():
    """Claude-code source uses claude-code-session tag."""
    mod = load_convert()
    data = make_conversation_data(source_type="claude-code")
    md = mod.convert_conversation(data)
    assert "claude-code-session" in md
    assert "claude-conversation" not in md


def test_source_tag_web_default():
    """No source (or web source) uses claude-conversation tag."""
    mod = load_convert()
    data = make_conversation_data()
    md = mod.convert_conversation(data)
    assert "claude-conversation" in md
    assert "claude-code-session" not in md


def test_subagents_in_frontmatter():
    """Subagents list appears in frontmatter."""
    mod = load_convert()
    data = make_conversation_data(
        subagents=["aaaa-bbbb--agent-explore-1234"],
        source_type="claude-code",
    )
    md = mod.convert_conversation(data)
    assert "subagents:" in md
    assert "aaaa-bbbb--agent-explore-1234" in md


def test_parent_session_in_frontmatter():
    """Parent session and agent_type appear in frontmatter for subagent conversations."""
    mod = load_convert()
    data = make_conversation_data(
        parent_session="aaaabbbb",
        agent_type="Explore",
        source_type="claude-code",
    )
    md = mod.convert_conversation(data)
    assert "parent_session: aaaabbbb" in md
    assert "agent_type: Explore" in md


def test_full_pipeline_with_db(tmp_path):
    """End-to-end: insert into DB with new schema, convert, check output."""
    mod = load_convert()

    db_path = tmp_path / "conversations.db"
    output_dir = tmp_path / "output"

    conn = sqlite3.connect(str(db_path))
    conn.execute("""
        CREATE TABLE conversations (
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

    data = make_conversation_data(
        name="Test Session",
        uuid="aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
        source_type="claude-code",
        messages=[
            {
                "sender": "human",
                "timestamp": "2026-03-09T10:00:00.000Z",
                "content": [{"type": "text", "text": "Hello"}],
            },
            {
                "sender": "assistant",
                "timestamp": "2026-03-09T10:00:05.000Z",
                "content": [{"type": "text", "text": "Hi"}],
            },
        ],
    )
    conn.execute(
        "INSERT INTO conversations VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
            "Test Session",
            "2026-03-09",
            "2026-03-09",
            json.dumps(data),
            "2026-03-09",
            "claude-code",
            100,
            30,
        ),
    )
    conn.commit()
    conn.close()

    mod.DB_PATH = db_path
    mod.OUTPUT_DIR = output_dir
    mod.main()

    files = list(output_dir.iterdir())
    assert len(files) == 1
    content = files[0].read_text()
    assert "claude-code-session" in content
    assert "## Exchange 1 \u2014 2026-03-09 10:00" in content
