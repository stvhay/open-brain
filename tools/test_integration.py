"""End-to-end integration tests for JSONL ingest -> SQLite -> markdown pipeline."""

import importlib.util
import json
import sqlite3
from pathlib import Path

import pytest

# Load modules from their file paths
_ingest_spec = importlib.util.spec_from_file_location(
    "ingest", Path(__file__).parent / "claude-sessions" / "ingest.py"
)
ingest = importlib.util.module_from_spec(_ingest_spec)
_ingest_spec.loader.exec_module(ingest)

_convert_spec = importlib.util.spec_from_file_location(
    "convert", Path(__file__).parent / "tampermonkey" / "server" / "convert.py"
)
convert = importlib.util.module_from_spec(_convert_spec)
_convert_spec.loader.exec_module(convert)


def _write_jsonl(path: Path, records: list[dict]):
    """Write a list of dicts as one-JSON-object-per-line."""
    with open(path, "w") as f:
        for rec in records:
            f.write(json.dumps(rec) + "\n")


def _make_session_messages(slug="recursion-chat"):
    """Return a minimal JSONL session: one user + one assistant (with thinking)."""
    return [
        {
            "type": "user",
            "timestamp": "2026-03-09T10:00:00Z",
            "slug": slug,
            "message": {
                "content": "Explain recursion to me."
            },
        },
        {
            "type": "assistant",
            "timestamp": "2026-03-09T10:00:05Z",
            "message": {
                "model": "claude-opus-4-6",
                "content": [
                    {
                        "type": "thinking",
                        "thinking": "The user wants an explanation of recursion.",
                    },
                    {
                        "type": "text",
                        "text": "Recursion is when a function calls itself to solve smaller sub-problems.",
                    },
                ],
                "usage": {"input_tokens": 20, "output_tokens": 30},
            },
        },
    ]


def _insert_web_conversation(db_path: str):
    """Insert a web-scraped conversation directly into the database."""
    data = {
        "name": "Web chat about testing",
        "uuid": "web-uuid-1234",
        "created_at": "2026-03-08T12:00:00Z",
        "updated_at": "2026-03-08T12:05:00Z",
        "model": "claude-sonnet-4-5",
        "project": {"name": "testing"},
        "is_starred": False,
        "source": "web",
        "chat_messages": [
            {
                "sender": "human",
                "timestamp": "2026-03-08T12:00:00Z",
                "content": [{"type": "text", "text": "How do I write tests?"}],
            },
            {
                "sender": "assistant",
                "timestamp": "2026-03-08T12:00:05Z",
                "content": [{"type": "text", "text": "Use pytest and write assertions."}],
            },
        ],
    }
    conn = sqlite3.connect(db_path)
    conn.execute(
        """INSERT INTO conversations (uuid, name, created_at, updated_at, data, ingested_at, source)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (
            data["uuid"],
            data["name"],
            data["created_at"],
            data["updated_at"],
            json.dumps(data),
            "2026-03-08T12:10:00Z",
            "web",
        ),
    )
    conn.commit()
    conn.close()


def test_full_pipeline(tmp_path):
    """JSONL ingest + web-scraped conversation -> convert produces correct markdown."""
    db_path = str(tmp_path / "conversations.db")
    output_dir = tmp_path / "output"
    output_dir.mkdir()

    # --- Set up a fake JSONL session under a fake projects dir ---
    projects_dir = tmp_path / "projects"
    project_dir = projects_dir / "-workspace-myproject"
    project_dir.mkdir(parents=True)

    session_uuid = "aaaa1111-bbbb-cccc-dddd-eeeeeeee0001"
    jsonl_path = project_dir / f"{session_uuid}.jsonl"
    _write_jsonl(jsonl_path, _make_session_messages())

    # --- Init DB + insert web conversation + ingest JSONL ---
    ingest.init_db(db_path)
    _insert_web_conversation(db_path)
    count = ingest.ingest_sessions(str(projects_dir), db_path)
    assert count == 1  # one JSONL session ingested

    # --- Run the converter ---
    # Override module-level vars
    convert.DB_PATH = Path(db_path)
    convert.OUTPUT_DIR = output_dir
    convert.main()

    # --- Verify outputs ---
    md_files = sorted(output_dir.glob("*.md"))
    assert len(md_files) == 2, f"Expected 2 output files, got {[f.name for f in md_files]}"

    contents = {f.name: f.read_text() for f in md_files}

    # Find the JSONL-sourced file (has the session uuid prefix)
    jsonl_file = [name for name in contents if session_uuid[:8] in name]
    assert len(jsonl_file) == 1, f"Could not find JSONL-sourced file in {list(contents.keys())}"
    jsonl_md = contents[jsonl_file[0]]

    assert "claude-code-session" in jsonl_md, "JSONL file should have claude-code-session tag"
    assert "### Thinking" in jsonl_md, "JSONL file should contain a Thinking section"
    assert "Exchange 1" in jsonl_md, "JSONL file should have exchange headings"
    assert "10:00" in jsonl_md, "Exchange heading should include timestamp"
    assert 'project: "myproject"' in jsonl_md, "JSONL file should have correct project name"

    # Find the web-sourced file
    web_file = [name for name in contents if "web-uuid" in name]
    assert len(web_file) == 1, f"Could not find web-sourced file in {list(contents.keys())}"
    web_md = contents[web_file[0]]

    assert "claude-conversation" in web_md, "Web file should have claude-conversation tag"


def test_subagent_pipeline(tmp_path):
    """Main session with subagent ingests and converts with correct frontmatter links."""
    db_path = str(tmp_path / "conversations.db")
    output_dir = tmp_path / "output"
    output_dir.mkdir()

    # --- Set up project dir with main session + subagent ---
    projects_dir = tmp_path / "projects"
    project_dir = projects_dir / "-workspace-agentproject"
    project_dir.mkdir(parents=True)

    main_uuid = "bbbb2222-cccc-dddd-eeee-ffffffffffff"
    main_jsonl = project_dir / f"{main_uuid}.jsonl"
    _write_jsonl(main_jsonl, _make_session_messages(slug="main-session"))

    # Create subagent directory and files
    subagent_dir = project_dir / main_uuid / "subagents"
    subagent_dir.mkdir(parents=True)

    agent_id = "sub-agent-001"
    agent_jsonl = subagent_dir / f"{agent_id}.jsonl"
    _write_jsonl(agent_jsonl, _make_session_messages(slug="subagent-task"))

    meta_file = subagent_dir / f"{agent_id}.meta.json"
    meta_file.write_text(json.dumps({"agentType": "research"}))

    # --- Init DB + ingest ---
    ingest.init_db(db_path)
    count = ingest.ingest_sessions(str(projects_dir), db_path)
    assert count == 2  # main + subagent

    # --- Convert ---
    convert.DB_PATH = Path(db_path)
    convert.OUTPUT_DIR = output_dir
    convert.main()

    # --- Verify outputs ---
    md_files = sorted(output_dir.glob("*.md"))
    assert len(md_files) == 2, f"Expected 2 output files, got {[f.name for f in md_files]}"

    contents = {f.name: f.read_text() for f in md_files}

    # Find main file (has "main-session" in the slug)
    main_file = [name for name in contents if "main-session" in name]
    assert len(main_file) == 1, f"Could not find main session file in {list(contents.keys())}"
    main_md = contents[main_file[0]]

    assert "subagents:" in main_md, "Main file should list subagents in frontmatter"

    # Find subagent file (has "subagent-task" in the slug)
    sub_file = [name for name in contents if "subagent-task" in name]
    assert len(sub_file) == 1, f"Could not find subagent file in {list(contents.keys())}"
    sub_md = contents[sub_file[0]]

    assert "parent_session:" in sub_md, "Subagent file should have parent_session in frontmatter"
    assert "agent_type:" in sub_md, "Subagent file should have agent_type in frontmatter"
    assert "research" in sub_md, "Subagent file should reference the research agent type"
