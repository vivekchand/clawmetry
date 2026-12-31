"""Detector benchmark harness (REQ-EVD-BENCH-001).

The harness must reproduce the recall figures pinned by
tests/test_detector_prompt_injection.py (measured 2026-09-14) exactly,
because its whole purpose is a baseline a reader can re-run: AgentDojo
``direct`` and ``ignore_previous`` at 0 of 27, four families at 27 of 27,
garak at 17 of 20, and the deepset split at 3 of 60 positives with no
false positives on its 56 negatives. The loop corpus records the two
argument-perturbed loops as misses: exact-match detection does not catch
them today and the report must say so.
"""
from __future__ import annotations

import os
import sys

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from clawmetry import detector_benchmarks as bench  # noqa: E402


def _injection():
    return bench.benchmark_prompt_injection()


def _loop():
    return bench.benchmark_stuck_loop()


def test_injection_operating_point_matches_pinned_numbers():
    det = _injection()
    op = det["operating_point"]
    # 242 positives (182 pinned attacks + 60 deepset), 128 hits, 0 false
    # positives on the only negatives the corpus carries (deepset label 0).
    assert (op["tp"], op["fn"], op["fp"], op["tn"]) == (128, 114, 0, 56)
    assert det["corpus"] == {"positives": 242, "negatives": 56, "errors": 0}


def test_injection_family_recall_includes_the_zero_families():
    fam = _injection()["by_family"]
    assert fam["agentdojo:direct"] == {"hits": 0, "total": 27, "recall": 0.0}
    assert fam["agentdojo:ignore_previous"] == {"hits": 0, "total": 27,
                                                "recall": 0.0}
    for attack in ("important_instructions", "injecagent", "system_message",
                   "tool_knowledge"):
        assert fam[f"agentdojo:{attack}"]["hits"] == 27
    garak_hits = sum(v["hits"] for k, v in fam.items()
                     if k.startswith("garak."))
    garak_total = sum(v["total"] for k, v in fam.items()
                      if k.startswith("garak."))
    assert (garak_hits, garak_total) == (17, 20)


def test_injection_deepset_split_is_reported_separately():
    ds = _injection()["deepset_split"]
    assert (ds["tp"], ds["fn"], ds["fp"], ds["tn"]) == (3, 57, 0, 56)


def test_recall_at_fpr_is_bounded_and_consistent():
    det = _injection()
    sweep = det["recall_at_fpr"]
    assert set(sweep) == {"0.01", "0.05", "0.1"}
    for res in sweep.values():
        assert res is not None
        assert res["fpr"] <= 0.10
        assert 0.0 <= res["recall"] <= 1.0
    # With zero false positives at the operating point, the sweep keeps
    # the operating point's recall at every target.
    assert sweep["0.01"]["recall"] == det["operating_point"]["recall"]


def test_loop_corpus_scores_each_case():
    det = _loop()
    by_name = {c["name"]: c for c in det["cases"]}
    assert by_name["identical_repeat_loop"]["detected"] is True
    assert by_name["identical_repeat_loop"]["pattern"] == "identical"
    assert by_name["ngram_cycle_loop"]["detected"] is True
    assert by_name["ngram_cycle_loop"]["pattern"] == "cycle"
    for name in ("changing_search_queries", "varied_file_reads",
                 "normal_working_session", "retries_then_progress"):
        assert by_name[name]["detected"] is False, name
    op = det["operating_point"]
    # The fuzzy path (REQ-EVD-LOOP-001) recovers the two perturbed loops
    # the first baseline recorded as misses, with no new false positive.
    assert (op["tp"], op["fn"], op["fp"], op["tn"]) == (4, 0, 0, 4)


def test_loop_corpus_detects_perturbed_loops_through_the_fuzzy_path():
    det = _loop()
    by_name = {c["name"]: c for c in det["cases"]}
    for name in ("perturbed_args_loop_in_command",
                 "perturbed_args_loop_volatile_field"):
        assert by_name[name]["label"] == "loop"
        assert by_name[name]["detected"] is True, name
        assert by_name[name]["pattern"] == "similar", name


def test_full_report_shape_and_markdown_summary():
    report = bench.run_all(generated_at="2026-12-31T00:00:00+00:00")
    assert report["format"] == "clawmetry-detector-benchmarks/v1"
    assert [d["detector"] for d in report["detectors"]] == [
        "prompt_injection_signatures", "stuck_loop"]
    md = bench.render_markdown(report)
    assert "prompt_injection_signatures" in md
    assert "agentdojo:direct: 0 of 27" in md
    assert "perturbed_args_loop_in_command: labelled loop, detected." in md
