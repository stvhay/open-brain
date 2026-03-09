"""Ingest Claude Code JSONL session transcripts into conversations.db."""

import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

SKIP_TYPES = {"system", "progress", "file-history-snapshot", "last-prompt"}

CLAUDE_PROJECTS_DIR = Path.home() / ".claude" / "projects"
DB_PATH = Path(__file__).parent.parent / "tampermonkey" / "server" / "conversations.db"


def init_db(db_path: str):
    """Create the conversations table with all columns."""
    conn = sqlite3.connect(db_path)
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


def parse_jsonl(path: str) -> list[dict]:
    """Read a JSONL file and return messages, filtering out SKIP_TYPES."""
    messages = []
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            msg = json.loads(line)
            if msg.get("type") not in SKIP_TYPES:
                messages.append(msg)
    return messages


def find_tool_name(assistant_content: list[dict], tool_use_id: str) -> str:
    """Find the tool name matching a tool_use_id in assistant content."""
    for block in assistant_content:
        if block.get("type") == "tool_use" and block.get("id") == tool_use_id:
            return block.get("name", "unknown_tool")
    return "unknown_tool"


def _project_name_from_dir(dirname: str) -> str:
    """Derive project name from directory: strip leading dash, take last segment."""
    # e.g. "-workspace" -> "workspace", "-home-dev-myproject" -> "myproject"
    name = dirname.lstrip("-")
    # Take the last segment if there are dashes (path separators)
    parts = name.split("-")
    return parts[-1] if parts else name


def transform_session(messages: list[dict], session_uuid: str, project_name: str) -> dict:
    """Transform parsed JSONL messages into the target JSON shape."""
    # Extract metadata from messages
    slug = None
    model = None
    total_input = 0
    total_output = 0
    timestamps = []

    for msg in messages:
        if msg.get("slug") and not slug:
            slug = msg["slug"]
        ts = msg.get("timestamp")
        if ts:
            timestamps.append(ts)
        if msg.get("type") == "assistant":
            message_data = msg.get("message", {})
            if message_data.get("model") and not model:
                model = message_data["model"]
            usage = message_data.get("usage", {})
            total_input += usage.get("input_tokens", 0)
            total_output += usage.get("output_tokens", 0)

    created_at = min(timestamps) if timestamps else None
    updated_at = max(timestamps) if timestamps else None
    name = slug or session_uuid

    # Build chat_messages with tool_result merging
    chat_messages = []

    i = 0
    while i < len(messages):
        msg = messages[i]
        msg_type = msg.get("type")

        if msg_type == "user":
            message_data = msg.get("message", {})
            content = message_data.get("content", "")

            # Check if this is a tool_result message
            is_tool_result = False
            if isinstance(content, list):
                # If all blocks are tool_result, merge into preceding assistant
                is_tool_result = all(
                    block.get("type") == "tool_result" for block in content
                )

            if is_tool_result and chat_messages and chat_messages[-1]["sender"] == "assistant":
                # Merge tool_results into the preceding assistant message
                prev_assistant = chat_messages[-1]
                for block in content:
                    tool_use_id = block.get("tool_use_id", "")
                    tool_name = find_tool_name(prev_assistant["content"], tool_use_id)
                    merged_block = {
                        "type": "tool_result",
                        "name": tool_name,
                        "tool_use_id": tool_use_id,
                        "content": block.get("content", ""),
                        "is_error": block.get("is_error", False),
                    }
                    prev_assistant["content"].append(merged_block)
            else:
                # Normal human message
                if isinstance(content, str):
                    content_blocks = [{"type": "text", "text": content}]
                else:
                    content_blocks = content

                chat_messages.append({
                    "sender": "human",
                    "timestamp": msg.get("timestamp"),
                    "content": content_blocks,
                })

        elif msg_type == "assistant":
            message_data = msg.get("message", {})
            content = message_data.get("content", [])

            chat_messages.append({
                "sender": "assistant",
                "timestamp": msg.get("timestamp"),
                "content": content if isinstance(content, list) else [{"type": "text", "text": str(content)}],
            })

        i += 1

    result = {
        "name": name,
        "uuid": session_uuid,
        "created_at": created_at,
        "updated_at": updated_at,
        "model": model,
        "project": {"name": project_name},
        "is_starred": False,
        "source": "claude-code",
        "chat_messages": chat_messages,
    }

    return result, total_input, total_output


def ingest_session_file(
    jsonl_path: str,
    session_uuid: str,
    project_name: str,
    db_path: str,
    extra_fields: dict | None = None,
) -> bool:
    """Ingest a single JSONL file into the database. Returns True if successful."""
    messages = parse_jsonl(jsonl_path)
    if not messages:
        return False

    data, total_input, total_output = transform_session(messages, session_uuid, project_name)

    if extra_fields:
        data.update(extra_fields)

    now = datetime.now(timezone.utc).isoformat()

    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        INSERT INTO conversations (uuid, name, created_at, updated_at, data, ingested_at, source, total_input_tokens, total_output_tokens)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(uuid) DO UPDATE SET
            name = excluded.name,
            updated_at = excluded.updated_at,
            data = excluded.data,
            ingested_at = excluded.ingested_at,
            source = excluded.source,
            total_input_tokens = excluded.total_input_tokens,
            total_output_tokens = excluded.total_output_tokens
        """,
        (
            session_uuid,
            data["name"],
            data["created_at"],
            data["updated_at"],
            json.dumps(data),
            now,
            "claude-code",
            total_input,
            total_output,
        ),
    )
    conn.commit()
    conn.close()
    return True


def ingest_sessions(projects_dir: str, db_path: str) -> int:
    """Scan all project directories and ingest JSONL sessions. Returns count of ingested sessions."""
    projects_path = Path(projects_dir)
    count = 0

    if not projects_path.exists():
        return 0

    for project_dir in sorted(projects_path.iterdir()):
        if not project_dir.is_dir():
            continue

        project_name = _project_name_from_dir(project_dir.name)

        # Find all .jsonl files in this project directory (not in subdirs)
        jsonl_files = sorted(project_dir.glob("*.jsonl"))

        for jsonl_file in jsonl_files:
            session_uuid = jsonl_file.stem

            # Check for subagent directory
            subagent_dir = project_dir / session_uuid / "subagents"
            subagent_infos = []

            if subagent_dir.exists() and subagent_dir.is_dir():
                for agent_file in sorted(subagent_dir.glob("*.jsonl")):
                    agent_id = agent_file.stem
                    meta_file = subagent_dir / f"{agent_id}.meta.json"
                    agent_type = None
                    if meta_file.exists():
                        meta = json.loads(meta_file.read_text())
                        agent_type = meta.get("agentType")

                    sub_uuid = f"{session_uuid}--{agent_id}"
                    extra = {
                        "parent_session": session_uuid[:8],
                    }
                    if agent_type:
                        extra["agent_type"] = agent_type

                    if ingest_session_file(
                        str(agent_file), sub_uuid, project_name, db_path, extra_fields=extra
                    ):
                        subagent_infos.append({
                            "uuid": sub_uuid,
                            "agent_id": agent_id,
                            "agent_type": agent_type,
                        })
                        count += 1

            # Ingest the main session
            extra = {}
            if subagent_infos:
                extra["subagents"] = subagent_infos

            if ingest_session_file(
                str(jsonl_file), session_uuid, project_name, db_path, extra_fields=extra
            ):
                count += 1

    return count


def main():
    """CLI entry point."""
    projects_dir = sys.argv[1] if len(sys.argv) > 1 else str(CLAUDE_PROJECTS_DIR)
    db_path = sys.argv[2] if len(sys.argv) > 2 else str(DB_PATH)

    init_db(db_path)
    count = ingest_sessions(projects_dir, db_path)
    print(f"Ingested {count} sessions into {db_path}")


if __name__ == "__main__":
    main()
