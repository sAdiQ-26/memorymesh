"""The decision benchmark in eval/: scoring arithmetic and the measured results."""

from __future__ import annotations

import pytest

from eval.run import Outcome, Scores, load_cases, markdown_report, run_benchmark


def outcome(expected, actual, split="core"):
    return Outcome("seq", split, 1, "text", expected, actual, "rule")


def test_precision_and_recall_per_label():
    scores = Scores([outcome("ADD", "ADD"), outcome("ADD", "UNPARSED"),
                     outcome("SUPERSEDE", "ADD"), outcome("REJECT", "REJECT")])
    add = scores.per_label["ADD"]
    assert (add["support"], add["predicted"], add["correct"]) == (2, 2, 1)
    assert add["precision"] == pytest.approx(0.5) and add["recall"] == pytest.approx(0.5)
    assert scores.per_label["SUPERSEDE"]["precision"] is None      # never predicted
    assert scores.per_label["SUPERSEDE"]["recall"] == 0.0
    assert scores.per_label["UNPARSED"]["recall"] is None          # never labelled
    assert scores.accuracy == pytest.approx(0.5)


def test_every_label_is_a_known_action():
    allowed = {"ADD", "CORROBORATE", "SUPERSEDE", "RETROACTIVE_INSERT", "REFINE", "COEXIST",
               "CONTRADICT", "REJECT"}
    cases = load_cases()
    labels = {step[3] for seq in cases["sequences"] for step in seq["steps"]}
    assert labels <= allowed
    assert {"core", "paraphrase"} == {seq["split"] for seq in cases["sequences"]}


@pytest.fixture(scope="module")
def outcomes():
    return run_benchmark()


def test_core_split_matches_every_label_but_one(outcomes):
    """Core was 60/60 before v2 item 3. One label now disagrees, on purpose.

    D5 (approved in the v2 plan): for a person, "based in" means where they live
    (lives_in), not their office. "Hank is based in Paris." is labelled CORROBORATE of
    Hank's Paris office; it is now a new lives_in claim (ADD). The label is left as
    written (labels are never edited to match the output); see eval/README.md.
    """
    core = [o for o in outcomes if o.split == "core"]
    assert len(core) == 60
    assert [(o.sequence, o.step, o.expected, o.actual)
            for o in core if o.expected != o.actual] == [
        ("office-move", 3, "CORROBORATE", "ADD")]
    assert {o.expected for o in core} == {
        "ADD", "CORROBORATE", "SUPERSEDE", "RETROACTIVE_INSERT", "REFINE", "COEXIST",
        "CONTRADICT", "REJECT"}


def test_paraphrase_results_match_the_published_table(outcomes):
    """eval/README.md reports these numbers; update both together."""
    paraphrase = [o for o in outcomes if o.split == "paraphrase"]
    assert len(paraphrase) == 26
    assert sum(o.expected == o.actual for o in paraphrase) == 15   # 13 before item 3
    # 10 before item 3, 7 after it, 8 after the item 3 follow-up: "Leo is now part of
    # the Platform team within Engineering." stored a garbled team value; it is now
    # reported as not understood instead.
    assert sum(o.actual == "UNPARSED" for o in paraphrase) == 8
    leo = [o for o in paraphrase if o.sequence == "para-now-part-of-team" and o.step == 2]
    assert [(o.expected, o.actual) for o in leo] == [("REFINE", "UNPARSED")]


def test_report_lists_mismatches(outcomes):
    report = markdown_report(outcomes)
    assert "| core | 27 | 60 | 59 | 0.98 |" in report
    assert "Mismatches (12):" in report


def test_retrieval_validation_set_matches_the_published_table():
    """eval/README.md reports this; the floor was tuned on this split only."""
    from eval.questions import run, summary
    from memorymesh.retrieval.ranking import RELEVANCE_FLOOR

    assert RELEVANCE_FLOOR == 0.65
    assert summary(run("dev", RELEVANCE_FLOOR)) == {
        "correct": 33, "total": 33, "wrong_answers": 0, "false_abstentions": 0,
        "missed_abstentions": 0}
    # Before item 4 (no floor, constraints dropped): 25/33, 8 wrong answers.
    # Constraints kept, no floor: 28 at item 4; 29 since Decision 50, because "What is
    # Server B's favourite opera?" now abstains on the preference path, without the floor.
    assert summary(run("dev", 0.0))["correct"] == 29
