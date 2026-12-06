"""Agent tool layer (remember, recall, explain) and the scripted chat demo."""

from __future__ import annotations

import pytest

from memorymesh.agent.chat import DEMO_SCRIPT, _parse_source, respond, run_demo
from memorymesh.agent.tools import TOOL_SPECS, MemoryTools


@pytest.fixture()
def tools(session, clock):
    return MemoryTools(session, clock=clock)


def test_answer_changes_after_a_supersession(tools):
    empty = tools.recall("What Python version does Server A use?")
    assert empty["answers"] == [] and empty["text"] == "Nothing in memory answers that."
    first = tools.remember("Server A uses Python 3.10.", "ops wiki", "document", "2025-01-15")
    assert first["decisions"][0]["action"] == "ADD"
    assert tools.recall("What Python version does Server A use?")["answers"][0]["value"] == "3.10"

    tools.remember("Server A migrated to Python 3.12.", "deploy log", "log", "2025-06-01")
    answer = tools.recall("What Python version does Server A use?")["answers"][0]
    assert (answer["value"], answer["status"], answer["contested"]) == ("3.12", "active", False)
    past = tools.recall("What Python version did Server A use in March 2025?")["answers"][0]
    assert past["value"] == "3.10"


def test_recall_reports_a_conflict_and_explain_shows_why(tools):
    tools.remember("Alice's office is in Berlin.", "hr system", "api", "2025-02-01")
    result = tools.remember("Alice's office is in Munich.", "office directory", "document",
                            "2025-02-01")
    assert result["decisions"][0]["action"] == "CONTRADICT"
    answer = tools.recall("Where is Alice's office?")["answers"][0]
    assert answer["contested"] is True and "unresolved conflict" in answer["text"]

    explained = tools.explain(answer["claim_id"])
    assert explained["found"] is True and "contested" in explained["text"]
    assert [d.split(" ")[0] for d in explained["decisions"]] == ["ADD", "CONTRADICT"]
    assert tools.explain(999) == {"found": False, "text": "No claim #999."}


def test_tool_specs_match_the_methods(tools):
    assert [s["name"] for s in TOOL_SPECS] == ["remember", "recall", "explain"]
    for spec in TOOL_SPECS:
        assert set(spec["input_schema"]["required"]) <= set(spec["input_schema"]["properties"])
    stored = tools.call("remember", {"text": "Carol speaks English.", "source": "hr system",
                                     "kind": "api", "when": "2025-01-01"})
    assert stored["decisions"][0]["action"] == "ADD"
    assert tools.call("recall", {"question": "What languages does Carol speak?"}
                      )["answers"][0]["value"] == "English"
    with pytest.raises(ValueError):
        tools.call("forget", {})


def test_chat_routing(tools):
    assert _parse_source("deploy log log") == ("deploy log", "log")
    assert _parse_source("ops wiki") == ("ops wiki", "user_statement")
    reply = respond(tools, "remember deploy log log: Server B uses Python 3.11.", "2025-01-01")
    assert reply.startswith("[ADD]")
    assert "3.11" in respond(tools, "What Python version does Server B use?")
    assert respond(tools, "explain 1").startswith("Claim #1: Server B")
    assert respond(tools, "Tell me about the weather") == "Nothing in memory answers that."


def test_scripted_demo_shows_the_answer_changing():
    transcript = run_demo(write=lambda _: None)
    assert len(transcript) == len(DEMO_SCRIPT)
    answers = [reply for line, reply in transcript if line.startswith("What Python")]
    assert answers[0] == "Nothing in memory answers that."
    assert answers[1].startswith("Answer: 3.10")
    assert answers[2].startswith("Answer: 3.12")
    assert answers[3].startswith("Answer: 3.12") and "Rejected: 1" in answers[3]
    alice = dict(transcript)["Where is Alice's office?"]
    assert "contested" in alice and "Munich" in alice


def test_recall_abstains_with_a_reason(tools):
    tools.remember("Server A uses Python 3.10.", "ops wiki", "document", "2025-01-15")
    result = tools.recall("Who won the World Cup?")
    assert result["abstained"] is True and result["answers"] == []
    assert result["text"] == "Nothing in memory answers that."
    assert "below the floor" in result["reason"]
    found = tools.recall("What Python version does Server A use?")
    assert found["abstained"] is False
    assert found["answers"][0]["evidence"] == ["ops wiki: Server A uses Python 3.10."]
