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


def test_core_split_matches_every_label(outcomes):
    core = [o for o in outcomes if o.split == "core"]
    assert len(core) == 60
    assert [o for o in core if o.expected != o.actual] == []
    assert {o.expected for o in core} == {
        "ADD", "CORROBORATE", "SUPERSEDE", "RETROACTIVE_INSERT", "REFINE", "COEXIST",
        "CONTRADICT", "REJECT"}


def test_paraphrase_results_match_the_published_table(outcomes):
    """eval/README.md reports these numbers; update both together."""
    paraphrase = [o for o in outcomes if o.split == "paraphrase"]
    assert len(paraphrase) == 26
    assert sum(o.expected == o.actual for o in paraphrase) == 13
    assert sum(o.actual == "UNPARSED" for o in paraphrase) == 10


def test_report_lists_mismatches(outcomes):
    report = markdown_report(outcomes)
    assert "| core | 27 | 60 | 60 | 1.00 |" in report
    assert "Mismatches (13):" in report
