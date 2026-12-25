"""Public product guides, independent of tickets and project memory."""
from __future__ import annotations

import hashlib
from pathlib import Path

from .config import installation_language

NAMES = (
    "hegemone-start-here", "ticket-management", "dependency-planning", "work-queue",
    "human-handoff", "agent-coordination", "memory", "delivery", "feedback",
)
ROOT = Path(__file__).with_name("skills")


def guide(name: str) -> dict[str, str]:
    if name not in NAMES:
        raise KeyError(name)
    language = installation_language()
    path = ROOT / language / f"{name}.md"
    if not path.is_file():
        language = "en"
        path = ROOT / language / f"{name}.md"
    body = path.read_text(encoding="utf-8")
    heading, usage, _ = body.split("\n\n", 2)
    return {
        "name": name, "description": heading.removeprefix("# "),
        "when_to_use": usage.partition(": ")[2], "language": language,
        "version": hashlib.sha256(f"{name}\0{language}\0{body}".encode()).hexdigest(),
        "body_md": body,
    }
