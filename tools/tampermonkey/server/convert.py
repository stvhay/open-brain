"""Convert Claude conversations from SQLite to Obsidian-flavored markdown."""

import json
import re
import sqlite3
from datetime import datetime
from pathlib import Path

DB_PATH = Path(__file__).parent / "conversations.db"
OUTPUT_DIR = Path(__file__).parent / "output"


def slugify(text: str, max_len: int = 60) -> str:
    text = text.lower().strip()
    text = re.sub(r"[^\w\s-]", "", text)
    text = re.sub(r"[\s_]+", "-", text)
    text = text.strip("-")
    return text[:max_len].rstrip("-")


def format_tool_use(block: dict) -> str:
    name = block.get("name", "unknown_tool")
    inp = block.get("input", {})
    lines = [f"**Tool call:** `{name}`"]
    if inp:
        formatted = json.dumps(inp, indent=2)
        # Truncate very large inputs
        if len(formatted) > 500:
            formatted = formatted[:500] + "\n... (truncated)"
        lines.append(f"```json\n{formatted}\n```")
    return "\n".join(lines)


def format_tool_result(block: dict) -> str:
    name = block.get("name", "unknown_tool")
    is_error = block.get("is_error", False)
    content = block.get("content", [])

    label = f"**Tool result:** `{name}`"
    if is_error:
        label += " (error)"

    text_parts = []
    for item in content if isinstance(content, list) else []:
        if isinstance(item, dict) and item.get("type") == "text":
            text_parts.append(item["text"])
        elif isinstance(item, str):
            text_parts.append(item)

    result_text = "\n".join(text_parts)
    if len(result_text) > 500:
        result_text = result_text[:500] + "\n... (truncated)"

    if result_text:
        return f"{label}\n```\n{result_text}\n```"
    return label


def format_timestamp(ts: str | None) -> str:
    """Extract 'YYYY-MM-DD HH:MM' from an ISO timestamp, or empty string if None."""
    if not ts or len(ts) < 16:
        return ""
    return ts[:10] + " " + ts[11:16]


def convert_conversation(data: dict) -> str:
    name = data.get("name") or "Untitled"
    model = data.get("model", "unknown")
    created = data.get("created_at", "")[:10]
    updated = data.get("updated_at", "")[:10]
    project = data.get("project", {}).get("name", "")
    uuid = data.get("uuid", "")
    is_starred = data.get("is_starred", False)
    messages = data.get("chat_messages", [])
    source = data.get("source", "web")
    parent_session = data.get("parent_session")
    subagents = data.get("subagents")
    agent_type = data.get("agent_type")

    # Obsidian YAML frontmatter
    if source == "claude-code":
        tags = ["claude-code-session"]
    else:
        tags = ["claude-conversation"]
    if project:
        tags.append(f"project/{slugify(project)}")

    frontmatter_lines = [
        "---",
        f"title: \"{name}\"",
        f"date: {created}",
        f"updated: {updated}",
        f"model: {model}",
    ]
    if project:
        frontmatter_lines.append(f"project: \"{project}\"")
    frontmatter_lines.append(f"uuid: {uuid}")
    frontmatter_lines.append(f"tags: [{', '.join(tags)}]")
    frontmatter_lines.append(f"exchanges: {len(messages) // 2}")
    if is_starred:
        frontmatter_lines.append("starred: true")
    if parent_session:
        frontmatter_lines.append(f"parent_session: {parent_session}")
    if agent_type:
        frontmatter_lines.append(f"agent_type: {agent_type}")
    if subagents:
        # subagents may be a list of dicts (from ingest) or strings
        sub_ids = []
        for s in subagents:
            if isinstance(s, dict):
                sub_ids.append(s.get("uuid", str(s)))
            else:
                sub_ids.append(str(s))
        frontmatter_lines.append(f"subagents: [{', '.join(sub_ids)}]")
    frontmatter_lines.append("---")

    parts = ["\n".join(frontmatter_lines), "", f"# {name}", ""]

    # Group messages into exchanges (human + assistant pairs)
    exchange_num = 0
    i = 0
    while i < len(messages):
        msg = messages[i]
        sender = msg.get("sender", "unknown")

        if sender == "human":
            exchange_num += 1
            ts = format_timestamp(msg.get("timestamp"))
            if ts:
                parts.append(f"## Exchange {exchange_num} \u2014 {ts}")
            else:
                parts.append(f"## Exchange {exchange_num}")
            parts.append("")
            parts.append("### Human")
            parts.append("")
            for block in msg.get("content", []):
                if block["type"] == "text" and block["text"].strip():
                    parts.append(block["text"].strip())
            parts.append("")

            # Look for assistant response next
            if i + 1 < len(messages) and messages[i + 1].get("sender") == "assistant":
                i += 1
                assistant_msg = messages[i]
                thinking_blocks = []
                text_blocks = []
                tool_blocks = []

                for block in assistant_msg.get("content", []):
                    if block["type"] == "thinking":
                        thinking_text = block.get("thinking", "").strip()
                        if thinking_text:
                            thinking_blocks.append(thinking_text)
                    elif block["type"] == "text":
                        text = block["text"].strip()
                        if text:
                            text_blocks.append(text)
                    elif block["type"] == "tool_use":
                        tool_blocks.append(format_tool_use(block))
                    elif block["type"] == "tool_result":
                        tool_blocks.append(format_tool_result(block))

                if thinking_blocks:
                    parts.append("### Thinking")
                    parts.append("")
                    parts.append("\n\n".join(thinking_blocks))
                    parts.append("")

                if tool_blocks:
                    parts.append("### Tools")
                    parts.append("")
                    parts.append("\n\n".join(tool_blocks))
                    parts.append("")

                if text_blocks:
                    parts.append("### Claude")
                    parts.append("")
                    parts.append("\n\n".join(text_blocks))
                    parts.append("")
        else:
            # Standalone assistant message (shouldn't happen often)
            exchange_num += 1
            ts = format_timestamp(msg.get("timestamp"))
            if ts:
                parts.append(f"## Exchange {exchange_num} \u2014 {ts}")
            else:
                parts.append(f"## Exchange {exchange_num}")
            parts.append("")
            for block in msg.get("content", []):
                if block["type"] == "text" and block["text"].strip():
                    parts.append(block["text"].strip())
            parts.append("")

        i += 1

    return "\n".join(parts)


def main():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row

    OUTPUT_DIR.mkdir(exist_ok=True)

    rows = conn.execute(
        "SELECT uuid, name, data FROM conversations ORDER BY updated_at DESC"
    ).fetchall()

    converted = 0
    for row in rows:
        data = json.loads(row["data"])
        name = data.get("name") or "Untitled"
        created = data.get("created_at", "")[:10]
        slug = slugify(name)
        short_uuid = row["uuid"][:8]
        filename = f"{created}-{slug}-{short_uuid}.md" if created else f"{slug}-{short_uuid}.md"

        md = convert_conversation(data)

        out_path = OUTPUT_DIR / filename
        out_path.write_text(md)
        converted += 1

    conn.close()
    print(f"Converted {converted} conversations to {OUTPUT_DIR}/")


if __name__ == "__main__":
    main()
