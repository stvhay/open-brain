"""Tests for Claude Code JSONL session ingester."""

import importlib.util
import json
import sqlite3
from pathlib import Path

# Load the module under test
def load_ingest():
    spec = importlib.util.spec_from_file_location(
        "ingest", Path(__file__).parent / "ingest.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def write_jsonl(path, lines):
    """Write a list of dicts as JSONL."""
    with open(path, "w") as f:
        for line in lines:
            f.write(json.dumps(line) + "\n")


def test_basic_ingest(tmp_path):
    """A simple two-message session is ingested with correct metadata."""
    mod = load_ingest()

    # Set up fake project dir: ~/.claude/projects/-workspace/session.jsonl
    project_dir = tmp_path / "projects" / "-workspace"
    project_dir.mkdir(parents=True)

    session_uuid = "abc12345-6789-0def-1234-567890abcdef"
    messages = [
        {
            "type": "user",
            "uuid": "msg-001",
            "timestamp": "2026-03-08T10:00:00.000Z",
            "message": {"content": "Hello, how are you?"},
            "sessionId": session_uuid,
            "slug": "lively-singing-bee",
        },
        {
            "type": "assistant",
            "uuid": "msg-002",
            "timestamp": "2026-03-08T10:00:05.000Z",
            "message": {
                "content": [
                    {"type": "thinking", "thinking": "The user is greeting me."},
                    {"type": "text", "text": "I'm doing well, thanks!"},
                ],
                "model": "claude-opus-4-6",
                "usage": {"input_tokens": 50, "output_tokens": 30},
            },
            "sessionId": session_uuid,
            "slug": "lively-singing-bee",
        },
    ]
    write_jsonl(project_dir / f"{session_uuid}.jsonl", messages)

    db_path = tmp_path / "conversations.db"
    mod.init_db(str(db_path))
    count = mod.ingest_sessions(str(tmp_path / "projects"), str(db_path))
    assert count == 1

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT * FROM conversations WHERE uuid = ?", (session_uuid,)).fetchone()
    conn.close()

    assert row is not None
    assert row["name"] == "lively-singing-bee"
    assert row["source"] == "claude-code"
    assert row["total_input_tokens"] == 50
    assert row["total_output_tokens"] == 30
    assert row["created_at"] == "2026-03-08T10:00:00.000Z"
    assert row["updated_at"] == "2026-03-08T10:00:05.000Z"

    data = json.loads(row["data"])
    assert data["uuid"] == session_uuid
    assert data["name"] == "lively-singing-bee"
    assert data["model"] == "claude-opus-4-6"
    assert data["project"]["name"] == "workspace"
    assert data["source"] == "claude-code"
    assert data["is_starred"] is False
    assert len(data["chat_messages"]) == 2

    human_msg = data["chat_messages"][0]
    assert human_msg["sender"] == "human"
    assert human_msg["content"][0]["type"] == "text"
    assert human_msg["content"][0]["text"] == "Hello, how are you?"

    assistant_msg = data["chat_messages"][1]
    assert assistant_msg["sender"] == "assistant"
    assert assistant_msg["content"][0]["type"] == "thinking"
    assert assistant_msg["content"][1]["type"] == "text"


def test_tool_result_merging(tmp_path):
    """Tool_result user messages are merged into the preceding assistant."""
    mod = load_ingest()

    project_dir = tmp_path / "projects" / "-workspace"
    project_dir.mkdir(parents=True)

    session_uuid = "tool-test-uuid-1234-5678-abcdef012345"
    messages = [
        {
            "type": "user",
            "uuid": "msg-001",
            "timestamp": "2026-03-08T10:00:00.000Z",
            "message": {"content": "Run ls for me"},
            "sessionId": session_uuid,
        },
        {
            "type": "assistant",
            "uuid": "msg-002",
            "timestamp": "2026-03-08T10:00:01.000Z",
            "message": {
                "content": [
                    {"type": "tool_use", "id": "toolu_abc123", "name": "Bash", "input": {"command": "ls"}},
                ],
                "model": "claude-opus-4-6",
                "usage": {"input_tokens": 40, "output_tokens": 20},
            },
            "sessionId": session_uuid,
        },
        {
            "type": "user",
            "uuid": "msg-003",
            "timestamp": "2026-03-08T10:00:02.000Z",
            "message": {
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "toolu_abc123",
                        "content": "file1.txt\nfile2.txt",
                        "is_error": False,
                    }
                ]
            },
            "sessionId": session_uuid,
        },
        {
            "type": "assistant",
            "uuid": "msg-004",
            "timestamp": "2026-03-08T10:00:03.000Z",
            "message": {
                "content": [
                    {"type": "text", "text": "Here are the files."},
                ],
                "model": "claude-opus-4-6",
                "usage": {"input_tokens": 60, "output_tokens": 15},
            },
            "sessionId": session_uuid,
        },
    ]
    write_jsonl(project_dir / f"{session_uuid}.jsonl", messages)

    db_path = tmp_path / "conversations.db"
    mod.init_db(str(db_path))
    mod.ingest_sessions(str(tmp_path / "projects"), str(db_path))

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT * FROM conversations WHERE uuid = ?", (session_uuid,)).fetchone()
    conn.close()

    data = json.loads(row["data"])
    msgs = data["chat_messages"]

    # Should be: human, assistant(tool_use + tool_result), assistant(text)
    assert len(msgs) == 3
    assert msgs[0]["sender"] == "human"
    assert msgs[1]["sender"] == "assistant"
    assert msgs[2]["sender"] == "assistant"

    # The first assistant should have tool_use followed by tool_result
    asst_content = msgs[1]["content"]
    assert asst_content[0]["type"] == "tool_use"
    assert asst_content[1]["type"] == "tool_result"
    assert asst_content[1]["name"] == "Bash"
    assert asst_content[1]["tool_use_id"] == "toolu_abc123"
    assert asst_content[1]["content"] == "file1.txt\nfile2.txt"
    assert asst_content[1]["is_error"] is False


def test_skipped_message_types(tmp_path):
    """System, progress, file-history-snapshot, last-prompt messages are filtered out."""
    mod = load_ingest()

    project_dir = tmp_path / "projects" / "-workspace"
    project_dir.mkdir(parents=True)

    session_uuid = "skip-test-uuid-1234-5678-abcdef012345"
    messages = [
        {
            "type": "system",
            "uuid": "sys-001",
            "timestamp": "2026-03-08T09:59:00.000Z",
            "message": {"content": "System init"},
            "sessionId": session_uuid,
        },
        {
            "type": "progress",
            "uuid": "prog-001",
            "timestamp": "2026-03-08T09:59:30.000Z",
            "message": {"content": "Loading..."},
            "sessionId": session_uuid,
        },
        {
            "type": "user",
            "uuid": "msg-001",
            "timestamp": "2026-03-08T10:00:00.000Z",
            "message": {"content": "Hello"},
            "sessionId": session_uuid,
        },
        {
            "type": "file-history-snapshot",
            "uuid": "fhs-001",
            "timestamp": "2026-03-08T10:00:01.000Z",
            "message": {"content": "snapshot data"},
            "sessionId": session_uuid,
        },
        {
            "type": "assistant",
            "uuid": "msg-002",
            "timestamp": "2026-03-08T10:00:05.000Z",
            "message": {
                "content": [{"type": "text", "text": "Hi!"}],
                "model": "claude-opus-4-6",
                "usage": {"input_tokens": 10, "output_tokens": 5},
            },
            "sessionId": session_uuid,
        },
        {
            "type": "last-prompt",
            "uuid": "lp-001",
            "timestamp": "2026-03-08T10:00:06.000Z",
            "message": {"content": "last prompt data"},
            "sessionId": session_uuid,
        },
    ]
    write_jsonl(project_dir / f"{session_uuid}.jsonl", messages)

    db_path = tmp_path / "conversations.db"
    mod.init_db(str(db_path))
    mod.ingest_sessions(str(tmp_path / "projects"), str(db_path))

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT * FROM conversations WHERE uuid = ?", (session_uuid,)).fetchone()
    conn.close()

    data = json.loads(row["data"])
    msgs = data["chat_messages"]
    assert len(msgs) == 2
    assert msgs[0]["sender"] == "human"
    assert msgs[1]["sender"] == "assistant"


def test_token_aggregation(tmp_path):
    """Token counts are summed across all assistant messages."""
    mod = load_ingest()

    project_dir = tmp_path / "projects" / "-workspace"
    project_dir.mkdir(parents=True)

    session_uuid = "token-test-uuid-1234-5678-abcdef01234"
    messages = [
        {
            "type": "user",
            "uuid": "msg-001",
            "timestamp": "2026-03-08T10:00:00.000Z",
            "message": {"content": "First question"},
            "sessionId": session_uuid,
        },
        {
            "type": "assistant",
            "uuid": "msg-002",
            "timestamp": "2026-03-08T10:00:01.000Z",
            "message": {
                "content": [{"type": "text", "text": "First answer"}],
                "model": "claude-opus-4-6",
                "usage": {"input_tokens": 100, "output_tokens": 50},
            },
            "sessionId": session_uuid,
        },
        {
            "type": "user",
            "uuid": "msg-003",
            "timestamp": "2026-03-08T10:00:02.000Z",
            "message": {"content": "Second question"},
            "sessionId": session_uuid,
        },
        {
            "type": "assistant",
            "uuid": "msg-004",
            "timestamp": "2026-03-08T10:00:03.000Z",
            "message": {
                "content": [{"type": "text", "text": "Second answer"}],
                "model": "claude-opus-4-6",
                "usage": {"input_tokens": 200, "output_tokens": 75},
            },
            "sessionId": session_uuid,
        },
    ]
    write_jsonl(project_dir / f"{session_uuid}.jsonl", messages)

    db_path = tmp_path / "conversations.db"
    mod.init_db(str(db_path))
    mod.ingest_sessions(str(tmp_path / "projects"), str(db_path))

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT * FROM conversations WHERE uuid = ?", (session_uuid,)).fetchone()
    conn.close()

    assert row["total_input_tokens"] == 300
    assert row["total_output_tokens"] == 125


def test_subagent_ingest(tmp_path):
    """Subagents are ingested as separate conversations with parent link."""
    mod = load_ingest()

    project_dir = tmp_path / "projects" / "-home-dev-myproject"
    project_dir.mkdir(parents=True)

    session_uuid = "parent-uuid-1234-5678-abcdef012345"
    agent_id = "agent-001"

    # Main session
    main_messages = [
        {
            "type": "user",
            "uuid": "msg-001",
            "timestamp": "2026-03-08T10:00:00.000Z",
            "message": {"content": "Do something"},
            "sessionId": session_uuid,
            "slug": "main-session",
        },
        {
            "type": "assistant",
            "uuid": "msg-002",
            "timestamp": "2026-03-08T10:00:01.000Z",
            "message": {
                "content": [{"type": "text", "text": "On it"}],
                "model": "claude-opus-4-6",
                "usage": {"input_tokens": 10, "output_tokens": 5},
            },
            "sessionId": session_uuid,
            "slug": "main-session",
        },
    ]
    write_jsonl(project_dir / f"{session_uuid}.jsonl", main_messages)

    # Subagent directory and files
    subagent_dir = project_dir / session_uuid / "subagents"
    subagent_dir.mkdir(parents=True)

    subagent_messages = [
        {
            "type": "user",
            "uuid": "sub-msg-001",
            "timestamp": "2026-03-08T10:00:02.000Z",
            "message": {"content": "Explore this"},
            "sessionId": session_uuid,
        },
        {
            "type": "assistant",
            "uuid": "sub-msg-002",
            "timestamp": "2026-03-08T10:00:03.000Z",
            "message": {
                "content": [{"type": "text", "text": "Found it"}],
                "model": "claude-opus-4-6",
                "usage": {"input_tokens": 20, "output_tokens": 10},
            },
            "sessionId": session_uuid,
        },
    ]
    write_jsonl(subagent_dir / f"{agent_id}.jsonl", subagent_messages)

    meta = {"agentType": "Explore"}
    (subagent_dir / f"{agent_id}.meta.json").write_text(json.dumps(meta))

    db_path = tmp_path / "conversations.db"
    mod.init_db(str(db_path))
    count = mod.ingest_sessions(str(tmp_path / "projects"), str(db_path))
    assert count == 2

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row

    # Check main session has subagents list
    main_row = conn.execute("SELECT * FROM conversations WHERE uuid = ?", (session_uuid,)).fetchone()
    main_data = json.loads(main_row["data"])
    assert "subagents" in main_data
    assert len(main_data["subagents"]) == 1

    # Check subagent
    sub_uuid = f"{session_uuid}--{agent_id}"
    sub_row = conn.execute("SELECT * FROM conversations WHERE uuid = ?", (sub_uuid,)).fetchone()
    assert sub_row is not None
    sub_data = json.loads(sub_row["data"])
    assert sub_data["parent_session"] == session_uuid[:8]
    assert sub_data["agent_type"] == "Explore"
    assert sub_data["project"]["name"] == "myproject"

    conn.close()


def test_upsert_on_reingest(tmp_path):
    """Re-ingesting the same session does not duplicate rows."""
    mod = load_ingest()

    project_dir = tmp_path / "projects" / "-workspace"
    project_dir.mkdir(parents=True)

    session_uuid = "upsert-test-uuid-1234-5678-abcdef0123"
    messages = [
        {
            "type": "user",
            "uuid": "msg-001",
            "timestamp": "2026-03-08T10:00:00.000Z",
            "message": {"content": "Hello"},
            "sessionId": session_uuid,
        },
        {
            "type": "assistant",
            "uuid": "msg-002",
            "timestamp": "2026-03-08T10:00:01.000Z",
            "message": {
                "content": [{"type": "text", "text": "Hi"}],
                "model": "claude-opus-4-6",
                "usage": {"input_tokens": 10, "output_tokens": 5},
            },
            "sessionId": session_uuid,
        },
    ]
    write_jsonl(project_dir / f"{session_uuid}.jsonl", messages)

    db_path = tmp_path / "conversations.db"
    mod.init_db(str(db_path))

    mod.ingest_sessions(str(tmp_path / "projects"), str(db_path))
    mod.ingest_sessions(str(tmp_path / "projects"), str(db_path))

    conn = sqlite3.connect(str(db_path))
    count = conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
    conn.close()

    assert count == 1
