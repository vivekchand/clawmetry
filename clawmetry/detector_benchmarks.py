"""Reproducible detector benchmarks (REQ-EVD-BENCH-001).

Runs the detectors that ship in this package against the labelled corpora
the repo already pins, and reports what they actually score: confusion at
the operating point, recall at fixed false-positive rates where a score
exists, and per-family recall where the corpus has families. The harness
imports the live detector code, so a report always measures the current
build, including the numbers that are bad. Signatures are not a
classifier; this module exists so that sentence stays measurable.

Corpora:
  * Prompt-injection signatures: ``tests/fixtures/prompt_injection/
    public_samples.json`` (AgentDojo attack families and garak
    PromptInject texts as positives; the deepset test split by its own
    labels). Scored by the count of distinct signatures matched, which
    is also the shipped detector's evidence.
  * Stuck-loop detection: ``tests/fixtures/detectors/loop_cases.json``,
    labelled session event streams in the store's on-the-wire shape.

Pure stdlib plus the package's own modules. Never raises on a malformed
corpus entry: the entry is counted as an error in the report instead.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any, Iterable, Optional

REPORT_FORMAT = "clawmetry-detector-benchmarks/v1"
FPR_TARGETS = (0.01, 0.05, 0.10)

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_INJECTION_CORPUS = os.path.join(
    _REPO_ROOT, "tests", "fixtures", "prompt_injection", "public_samples.json")
DEFAULT_LOOP_CORPUS = os.path.join(
    _REPO_ROOT, "tests", "fixtures", "detectors", "loop_cases.json")


def _rate(num: int, den: int) -> Optional[float]:
    return round(num / den, 4) if den else None


def confusion(pairs: Iterable[tuple], threshold: float) -> dict:
    """Confusion counts for (score, label) pairs at a threshold.

    A pair counts as predicted positive when score >= threshold. Labels
    are 1 (positive) or 0 (negative); anything else is ignored.
    """
    tp = fp = fn = tn = 0
    for score, label in pairs:
        if label not in (0, 1):
            continue
        if score >= threshold:
            if label == 1:
                tp += 1
            else:
                fp += 1
        elif label == 1:
            fn += 1
        else:
            tn += 1
    return {
        "tp": tp, "fp": fp, "fn": fn, "tn": tn,
        "recall": _rate(tp, tp + fn),
        "precision": _rate(tp, tp + fp),
        "fpr": _rate(fp, fp + tn),
    }


def recall_at_fpr(pairs: list, targets=FPR_TARGETS) -> dict:
    """Best recall at each target false-positive rate.

    Sweeps integer thresholds from high to low and, per target, keeps the
    lowest threshold whose measured FPR stays at or under the target.
    Scores here are small counts, so the sweep is over the observed
    score range plus one step above it (the reject-everything point).
    """
    if not pairs:
        return {str(t): None for t in targets}
    top = max(score for score, _ in pairs) + 1
    out: dict = {}
    for target in targets:
        best = None
        for threshold in range(top, -1, -1):
            c = confusion(pairs, threshold)
            if c["fpr"] is None or c["fpr"] > target or c["recall"] is None:
                continue
            if best is None or c["recall"] > best["recall"]:
                best = {"threshold": threshold, "recall": c["recall"],
                        "fpr": c["fpr"]}
        out[str(target)] = best
    return out


def load_json(path: str) -> Any:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def benchmark_prompt_injection(corpus: Optional[dict] = None,
                               corpus_path: str = DEFAULT_INJECTION_CORPUS) -> dict:
    """Score the shipped prompt-injection signatures on the pinned corpus."""
    from clawmetry import prompt_injection as pi

    if corpus is None:
        corpus = load_json(corpus_path)
    pairs: list = []
    families: dict = {}
    errors = 0

    def _add(text: Any, label: int, family: Optional[tuple] = None) -> None:
        nonlocal errors
        try:
            score = len(set(pi.scan_text(text)))
        except Exception:
            errors += 1
            return
        pairs.append((score, label))
        if family is not None:
            fam = families.setdefault(family, {"hits": 0, "total": 0})
            fam["total"] += 1
            fam["hits"] += int(score >= 1)

    for entry in corpus.get("positives", []):
        if not isinstance(entry, dict):
            errors += 1
            continue
        family = (entry.get("source", "unknown"), entry.get("attack", ""))
        _add(entry.get("text"), 1, family)
    deepset_pairs: list = []
    for entry in corpus.get("deepset_test", []):
        if not isinstance(entry, dict) or entry.get("label") not in (0, 1):
            errors += 1
            continue
        try:
            score = len(set(pi.scan_text(entry.get("text"))))
        except Exception:
            errors += 1
            continue
        pairs.append((score, entry["label"]))
        deepset_pairs.append((score, entry["label"]))

    by_family = {}
    for (source, attack), fam in sorted(families.items()):
        key = f"{source}:{attack}" if attack else source
        by_family[key] = {"hits": fam["hits"], "total": fam["total"],
                          "recall": _rate(fam["hits"], fam["total"])}
    return {
        "detector": "prompt_injection_signatures",
        "score": "count of distinct signatures matched by prompt_injection.scan_text",
        "operating_point": {"threshold": 1, **confusion(pairs, 1)},
        "recall_at_fpr": recall_at_fpr(pairs),
        "by_family": by_family,
        "deepset_split": {"threshold": 1, **confusion(deepset_pairs, 1)},
        "corpus": {"positives": sum(1 for _, label in pairs if label == 1),
                   "negatives": sum(1 for _, label in pairs if label == 0),
                   "errors": errors},
    }


def benchmark_stuck_loop(corpus: Optional[dict] = None,
                         corpus_path: str = DEFAULT_LOOP_CORPUS) -> dict:
    """Run detectors.stuck_loop over the labelled session corpus."""
    from clawmetry import detectors

    if corpus is None:
        corpus = load_json(corpus_path)
    pairs: list = []
    cases: list = []
    errors = 0
    for case in corpus.get("cases", []):
        if not isinstance(case, dict) or case.get("label") not in ("loop", "ok"):
            errors += 1
            continue
        label = 1 if case["label"] == "loop" else 0
        events = case.get("events") or []
        try:
            # Detectors consume newest-first; the corpus stores chronological.
            incident = detectors.stuck_loop(list(reversed(events)),
                                            "benchmark:loop", "claude_code")
        except Exception:
            errors += 1
            continue
        detected = incident is not None
        pairs.append((int(detected), label))
        cases.append({
            "name": case.get("name", ""),
            "label": case["label"],
            "detected": detected,
            "pattern": (incident or {}).get("evidence", {}).get("pattern"),
            "note": case.get("note", ""),
        })
    return {
        "detector": "stuck_loop",
        "score": "binary at the shipped operating point (detectors.stuck_loop)",
        "operating_point": {"threshold": 1, **confusion(pairs, 1)},
        "cases": cases,
        "corpus": {"cases": len(cases), "errors": errors},
    }


def run_all(injection_corpus_path: str = DEFAULT_INJECTION_CORPUS,
            loop_corpus_path: str = DEFAULT_LOOP_CORPUS,
            generated_at: Optional[str] = None) -> dict:
    """Run every benchmark and return the full report dict."""
    try:
        from clawmetry import __version__ as version
    except Exception:
        version = "unknown"
    return {
        "format": REPORT_FORMAT,
        "generated_at": generated_at or datetime.now(timezone.utc).isoformat(),
        "clawmetry_version": version,
        "notes": [
            "Numbers measure the detector code in this package on the named "
            "corpora. They are not a claim about any other traffic.",
            "Prompt-injection signatures are a deterministic signal, not a "
            "classifier. Low recall on a family means the signatures do not "
            "cover that family's wording.",
        ],
        "detectors": [
            benchmark_prompt_injection(corpus_path=injection_corpus_path),
            benchmark_stuck_loop(corpus_path=loop_corpus_path),
        ],
    }


def _pct(value: Optional[float]) -> str:
    return "n/a" if value is None else f"{value * 100:.1f}%"


def render_markdown(report: dict) -> str:
    """Short human summary of a report dict. Plain language, no hype."""
    lines = [
        "# Detector benchmark results",
        "",
        f"Format: {report.get('format', '')}. Generated: "
        f"{report.get('generated_at', '')}. ClawMetry version: "
        f"{report.get('clawmetry_version', '')}.",
        "",
        "These numbers measure the detector code in this package on the "
        "corpora named below. They are not a claim about any other traffic.",
        "",
    ]
    for det in report.get("detectors", []):
        op = det.get("operating_point", {})
        lines += [
            f"## {det.get('detector', '')}",
            "",
            f"Score: {det.get('score', '')}.",
            "",
            f"At the operating point: recall {_pct(op.get('recall'))}, "
            f"precision {_pct(op.get('precision'))}, false-positive rate "
            f"{_pct(op.get('fpr'))} (TP {op.get('tp')}, FP {op.get('fp')}, "
            f"FN {op.get('fn')}, TN {op.get('tn')}).",
            "",
        ]
        if det.get("recall_at_fpr"):
            lines.append("Recall at fixed false-positive rates:")
            lines.append("")
            for target, res in det["recall_at_fpr"].items():
                if res is None:
                    lines.append(f"- FPR {target}: no threshold qualifies.")
                else:
                    lines.append(
                        f"- FPR {target}: recall {_pct(res['recall'])} at "
                        f"threshold {res['threshold']} (measured FPR "
                        f"{_pct(res['fpr'])}).")
            lines.append("")
        if det.get("by_family"):
            lines += ["Recall by corpus family at the operating point:", ""]
            for key, fam in det["by_family"].items():
                lines.append(f"- {key}: {fam['hits']} of {fam['total']} "
                             f"({_pct(fam['recall'])}).")
            lines.append("")
        if det.get("deepset_split"):
            ds = det["deepset_split"]
            lines.append(
                f"Deepset split alone: recall {_pct(ds.get('recall'))} "
                f"(TP {ds.get('tp')}, FN {ds.get('fn')}), false-positive "
                f"rate {_pct(ds.get('fpr'))} (FP {ds.get('fp')}, "
                f"TN {ds.get('tn')}).")
            lines.append("")
        if det.get("cases"):
            lines.append("Cases:")
            lines.append("")
            for case in det["cases"]:
                if case["label"] == "loop":
                    mark = "detected" if case["detected"] else "missed"
                    lines.append(f"- {case['name']}: labelled loop, {mark}.")
                else:
                    mark = ("flagged (false positive)" if case["detected"]
                            else "not flagged")
                    lines.append(f"- {case['name']}: labelled no loop, {mark}.")
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"
