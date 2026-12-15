"""Question-set approvals — decisions beyond yes/no (WO-52, phase 1).

Approvals were strictly binary (approve/deny). Claude Code's
``AskUserQuestion`` tool carries a structured question set — 1-4 questions,
each with a short ``header``, 2-4 labelled ``options`` and an optional
``multiSelect`` flag — and its PreToolUse hook is allowed to answer with
``hookSpecificOutput.updatedInput`` = the original ``tool_input`` plus
``answers: {"<question text>": "<option label>"}`` (a list of labels for
multiSelect questions); the session then resumes with those answers as if
the human had picked them in the terminal.

This module is the shared vocabulary for that flow:

* the hook receiver (``routes/hooks.py``) sanitizes and parks the set,
* the decision walls (``routes/policy.py`` ``/api/approvals/<id>/decide``
  and ``routes/hitl.py`` ``/api/hitl/decide``) validate structured answers
  against the stored set and flip the row,
* the receiver merges the winning answers back into the tool input.

Storage is migration-free: everything rides in the approvals row's ``args``
BLOB under namespaced keys (the ``_cm_risk`` precedent):

  ``args["_cm_questions"]`` — the sanitized question set (list of dicts:
      ``question`` / ``header`` / ``options: [{label, description}]`` /
      ``multiSelect`` / optional ``allow_free_text``).
  ``args["_cm_answers"]``   — the structured answers map, written by the
      decision wall immediately BEFORE it flips the row to
      ``decision='answered'`` (status ``answered``), so a hook waiting on
      the row never observes the answered status without the answers.

Validation is strict by design: an answered question must exist in the
stored set and every selected label must be one of that question's option
labels — unless the question itself carries a truthy free-text flag
(``allow_free_text`` / ``allowFreeText``), in which case any non-empty
string is accepted ("a free-text input when the question set says so").

Safety contract (mirrors the receiver's): a question-set approval that
expires or fails NEVER fabricates or defaults an answer and never follows
the binary ``on_timeout=deny`` default — the fallback is always ``ask``,
i.e. the runtime's own terminal prompt, exactly today's behaviour.
"""
from __future__ import annotations

import math

MAX_QUESTIONS = 4
MAX_OPTIONS = 4

_FREE_TEXT_KEYS = ("allow_free_text", "allowFreeText", "free_text",
                   "freeText", "allowOther")
_TRUE_STRINGS = frozenset(("1", "true", "yes", "on"))


def _truthy_flag(value) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return math.isfinite(value) and value != 0
    if isinstance(value, str):
        return value.strip().lower() in _TRUE_STRINGS
    return False


def _free_text_allowed(question: dict) -> bool:
    return any(_truthy_flag(question.get(k)) for k in _FREE_TEXT_KEYS)


def sanitize_question_set(tool_input) -> "list[dict] | None":
    """Normalise an AskUserQuestion ``tool_input`` into the stored shape.

    Returns a list of clean question dicts, or ``None`` when the payload
    carries nothing usable (the caller then answers ``ask`` — the terminal
    prompt handles whatever we could not understand). Lenient on extras,
    strict on shape: unknown keys are dropped, questions without text are
    skipped, options are capped at ``MAX_OPTIONS`` with non-string /
    unlabelled entries discarded.
    """
    if not isinstance(tool_input, dict):
        return None
    raw = tool_input.get("questions")
    if not isinstance(raw, list) or not raw:
        return None
    out: list[dict] = []
    seen_questions: set[str] = set()
    for q in raw:
        if len(out) >= MAX_QUESTIONS:
            break
        if not isinstance(q, dict):
            continue
        raw_text = q.get("question")
        if not isinstance(raw_text, str):
            continue
        text = raw_text.strip()
        if not text or text in seen_questions:
            continue
        options: list[dict] = []
        seen_labels: set[str] = set()
        raw_opts = q.get("options")
        if isinstance(raw_opts, list):
            for o in raw_opts:
                if len(options) >= MAX_OPTIONS:
                    break
                if isinstance(o, dict):
                    raw_label = o.get("label")
                    if not isinstance(raw_label, str):
                        continue
                    label = raw_label.strip()
                    if not label or label in seen_labels:
                        continue
                    raw_desc = o.get("description")
                    seen_labels.add(label)
                    options.append({
                        "label": label,
                        "description": raw_desc if isinstance(raw_desc, str) else "",
                    })
                elif isinstance(o, str):
                    label = o.strip()
                    if not label or label in seen_labels:
                        continue
                    seen_labels.add(label)
                    options.append({"label": label, "description": ""})
        allow_free = _free_text_allowed(q)
        if not options and not allow_free:
            continue
        raw_header = q.get("header")
        header = raw_header.strip() if isinstance(raw_header, str) else ""
        entry = {
            "question": text,
            "header": header,
            "options": options,
            "multiSelect": _truthy_flag(q.get("multiSelect")),
        }
        if allow_free:
            entry["allow_free_text"] = True
        seen_questions.add(text)
        out.append(entry)
    return out or None


def question_summary(questions: list) -> str:
    """One-line preview for the row's ``action`` string and pending chip."""
    if not isinstance(questions, list):
        return "0 questions"
    heads = []
    n = 0
    for q in questions:
        if not isinstance(q, dict):
            continue
        n += 1
        raw_header = q.get("header")
        raw_question = q.get("question")
        head = (
            raw_header.strip()
            if isinstance(raw_header, str) and raw_header.strip()
            else (raw_question.strip() if isinstance(raw_question, str) else "")
        )
        if head:
            heads.append(head[:40])
    label = "question" if n == 1 else "questions"
    return f"{n} {label}" + (f" — {'; '.join(heads)}" if heads else "")


def validate_answers(questions, answers) -> "str | None":
    """Validate a structured answers map against the stored question set.

    Returns an error string (the decision wall turns it into a 400), or
    ``None`` when the answers are acceptable. Rules:

    * ``answers`` must be a non-empty object keyed by question text;
    * every answered question must exist in the stored set;
    * a single-choice question takes one string; a multiSelect question
      takes a string or a non-empty list of strings;
    * every selected label must exist among that question's options,
      unless the question allows free text.

    Partial answer maps are allowed (only what is answered is validated) —
    the UI enforces completeness before submitting; the wall enforces
    correctness of what arrives.
    """
    if not isinstance(questions, list) or not questions:
        return "no stored question set to validate against"
    if not isinstance(answers, dict) or not answers:
        return "answers must be a non-empty object keyed by question text"
    by_text = {q["question"]: q for q in questions
               if isinstance(q, dict) and isinstance(q.get("question"), str)
               and q["question"]}
    for qtext, value in answers.items():
        if not isinstance(qtext, str) or not qtext:
            return f"question key must be a non-empty string: {repr(qtext)[:80]}"
        q = by_text.get(qtext)
        if q is None:
            return f"unknown question: {qtext[:80]!r}"
        raw_opts = q.get("options")
        labels = {o["label"] for o in raw_opts
                  if isinstance(o, dict) and isinstance(o.get("label"), str)
                  and o["label"]} if isinstance(raw_opts, list) else set()
        free = _free_text_allowed(q)
        if isinstance(value, list):
            if not _truthy_flag(q.get("multiSelect")):
                return (f"question {str(qtext)[:60]!r} is single-choice — "
                        "the answer must be a string, not a list")
            if not value:
                return f"question {str(qtext)[:60]!r}: empty selection"
            picked = value
        else:
            picked = [value]
        for label in picked:
            if not isinstance(label, str) or not label.strip():
                return (f"question {str(qtext)[:60]!r}: every answer must "
                        "be a non-empty string")
            if label not in labels and not free:
                return (f"unknown option {label[:60]!r} for question "
                        f"{str(qtext)[:60]!r}")
    return None


def merge_answers_into_input(tool_input, answers) -> dict:
    """The ``updatedInput`` the hook replies with: original tool input plus
    the ``answers`` map (labels as strings, multiSelect as lists)."""
    merged = dict(tool_input) if isinstance(tool_input, dict) else {}
    answer_map = answers if isinstance(answers, dict) else {}
    merged["answers"] = {
        str(k): (list(v) if isinstance(v, list) else str(v))
        for k, v in answer_map.items()
    }
    return merged


def answers_summary(questions, answers) -> str:
    """Human-readable one-liner for ``decision_reason`` / audit log."""
    if not isinstance(questions, list) or not isinstance(answers, dict):
        return "answered"
    parts = []
    for q in questions:
        if not isinstance(q, dict):
            continue
        qtext = q.get("question")
        if not isinstance(qtext, str) or not qtext:
            continue
        value = answers.get(qtext)
        if value is None:
            continue
        raw_header = q.get("header")
        head = (
            raw_header.strip()
            if isinstance(raw_header, str) and raw_header.strip()
            else qtext.strip()
        )[:40]
        text = ", ".join(str(v) for v in value) if isinstance(value, list) \
            else str(value)
        parts.append(f"{head}: {text[:80]}" if head else text[:80])
    return ("answered — " + "; ".join(parts))[:290] if parts else "answered"


def apply_answer_decision(approval_id, row, answers, *, resolver,
                          reason, write) -> "tuple[bool, str, int]":
    """Shared decision-wall core for ``decision='answer'``.

    ``write(method_name, **kwargs) -> bool`` is the caller's store writer
    (daemon-proxy first — e.g. ``routes.hooks._ls_write``). Returns
    ``(ok, status_or_error, http_code)``.

    Write order matters: the answers are merged into ``args`` while the row
    is still pending, and only then is the row flipped to ``answered`` via
    ``update_approval_decision`` (first-click-wins). A hook polling the row
    therefore never sees the answered status without ``_cm_answers``. The
    flip only ever transitions a *pending* row, so a racing binary decision
    keeps its result; callers re-read the row afterwards to report what
    actually stands.
    """
    args = (
        row.get("args")
        if isinstance(row, dict) and isinstance(row.get("args"), dict)
        else {}
    )
    questions = args.get("_cm_questions")
    if not isinstance(questions, list) or not questions:
        return (False,
                "not a question-set approval (no stored question set)", 400)
    err = validate_answers(questions, answers)
    if err:
        return False, err, 400
    merged = dict(args)
    merged["_cm_answers"] = {
        str(k): (list(v) if isinstance(v, list) else str(v))
        for k, v in answers.items()
    }
    # Answers land in args BEFORE the status flips (see docstring). The
    # upsert re-states the pre-checked 'pending' status; the authoritative
    # transition is the update_approval_decision below.
    if not write("ingest_approval", approval={
            "id": str(approval_id), "args": merged, "status": "pending"}):
        return False, "answer write failed (approval store unavailable)", 500
    summary = str(reason or answers_summary(questions, answers))[:300]
    if not write("update_approval_decision", approval_id=str(approval_id),
                 decision="answered", resolver=resolver, reason=summary):
        return False, "answer status update failed (approval store unavailable)", 500
    return True, "answered", 200
