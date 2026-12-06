"""A small chat loop over the memory tools. No LLM, no API key.

    python -m memorymesh.agent              # interactive, in-memory database
    python -m memorymesh.agent --demo       # scripted conversation
    python -m memorymesh.agent --db sqlite:///memorymesh.db

Commands in the loop:
    remember [source kind]: text    store a statement, e.g.
                                    "remember deploy log log: Server A migrated to Python 3.12."
    explain N                       provenance and decisions of claim N
    anything else                   a question, answered with recall

The loop is a stand-in for an agent: it routes each line to one tool and
prints the tool's answer. An LLM agent would call the same tools through
TOOL_SPECS in memorymesh/agent/tools.py.
"""

from __future__ import annotations

import argparse
import re
import sys
from typing import Callable

from memorymesh.agent.tools import MemoryTools
from memorymesh.core.db import init_db, make_engine, make_session_factory
from memorymesh.core.models import SourceKind
from memorymesh.core.timeutil import Clock, FixedClock

REMEMBER_RE = re.compile(r"^remember(?:\s+(?P<source>[^:]+?))?\s*:\s*(?P<text>.+)$", re.I)
EXPLAIN_RE = re.compile(r"^explain\s+#?(?P<id>\d+)$", re.I)
KINDS = {k.value for k in SourceKind}

# (who speaks, line, ISO date the statement is made). The agent's answers are printed
# by the tools. Read top to bottom: the same question gets different answers as the
# memory learns.
DEMO_SCRIPT: list[tuple[str, str, str]] = [
    ("user", "What Python version does Server A use?", "2025-01-10"),
    ("user", "remember ops wiki document: Server A uses Python 3.10.", "2025-01-15"),
    ("user", "What Python version does Server A use?", "2025-02-01"),
    ("user", "remember deploy log log: Server A migrated to Python 3.12.", "2025-06-01"),
    ("user", "What Python version does Server A use?", "2025-06-02"),
    ("user", "remember slack rumor hearsay: I heard Server A runs Python 2.7.", "2025-06-10"),
    ("user", "What Python version does Server A use?", "2025-06-11"),
    ("user", "remember hr system api: Alice's office is in Berlin.", "2025-06-20"),
    ("user", "remember office directory document: Alice's office is in Munich.", "2025-06-20"),
    ("user", "Where is Alice's office?", "2025-07-01"),
    ("user", "explain 1", "2025-07-01"),
]


def _parse_source(raw: str | None) -> tuple[str, str]:
    """'deploy log log' -> ('deploy log', 'log'); a last word that is not a kind is part
    of the name."""
    if not raw:
        return "user", "user_statement"
    words = raw.split()
    if len(words) > 1 and words[-1].lower() in KINDS:
        return " ".join(words[:-1]), words[-1].lower()
    return raw.strip(), "user_statement"


def respond(tools: MemoryTools, line: str, when: str | None = None) -> str:
    """Route one line to a tool and return the text to show."""
    line = line.strip()
    match = REMEMBER_RE.match(line)
    if match:
        source, kind = _parse_source(match["source"])
        result = tools.remember(match["text"], source=source, kind=kind, when=when)
        return "\n".join(f"[{d['action']}] {d['reason']}" + (
            "".join(f"\n  then {f}" for f in d["follow_ups"])) for d in result["decisions"])
    match = EXPLAIN_RE.match(line)
    if match:
        result = tools.explain(int(match["id"]))
        return "\n".join([result["text"], *(f"  - {d}" for d in result.get("decisions", []))])
    return tools.recall(line)["text"]


def run_demo(write: Callable[[str], None] = print) -> list[tuple[str, str]]:
    """Play DEMO_SCRIPT on a fresh in-memory database. Returns (line, reply) pairs."""
    engine = make_engine("sqlite://")
    init_db(engine)
    clock = FixedClock(DEMO_SCRIPT[0][2])
    transcript: list[tuple[str, str]] = []
    try:
        with make_session_factory(engine)() as session:
            tools = MemoryTools(session, clock=clock)
            for _, line, when in DEMO_SCRIPT:
                clock.set(when)
                is_statement = bool(REMEMBER_RE.match(line))
                reply = respond(tools, line, when if is_statement else None)
                transcript.append((line, reply))
                write(f"[{when}] you> {line}\nmemory> {reply}\n")
    finally:
        engine.dispose()
    return transcript


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Chat with MemoryMesh through its tools.")
    parser.add_argument("--demo", action="store_true", help="play the scripted conversation")
    parser.add_argument("--db", default="sqlite://", help="SQLAlchemy URL (default: in memory)")
    args = parser.parse_args(argv)
    if args.demo:
        run_demo()
        return 0
    engine = make_engine(args.db)
    init_db(engine)
    with make_session_factory(engine)() as session:
        tools = MemoryTools(session, clock=Clock())
        print("MemoryMesh chat. 'remember [source kind]: text', 'explain N', or ask. "
              "Ctrl-D to quit.")
        for line in sys.stdin:
            if line.strip():
                print(respond(tools, line))
    engine.dispose()
    return 0
