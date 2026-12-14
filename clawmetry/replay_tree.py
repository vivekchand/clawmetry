"""Pure replay-tree builder — no Flask dependency.

Extracted from ``routes/sessions.py`` so runtime-fixture tests can import
``_build_replay_tree`` without requiring a Flask install.
"""
from __future__ import annotations

_REPLAY_TREE_MAX_DEPTH = 32

# Most replay events one tree response carries. The earliest rows are kept,
# so a cut tree is a coherent prefix of the session. Stays under the 10000
# row ceiling ``routes.local_query._coerce_args`` applies to the
# ``replay_events`` shape, with room for the one extra row that detects the
# cut.
_REPLAY_TREE_MAX_EVENTS = 8000

# Most stored branches one tree response lists.
_REPLAY_TREE_MAX_BRANCHES = 32


def _replay_stored_branches(listed) -> list[dict]:
    """The other branches a mapper stored as their own replay streams.

    Each row of the mode payload's ``branches`` names the session id its
    events are stored under. A row without a usable id is dropped, because
    the viewer could not open it. ``entries`` counts the entries only that
    branch holds, ``shared_entries`` the ones it has in common with the
    active branch.
    """
    if not isinstance(listed, list):
        return []
    out: list[dict] = []
    seen: set[str] = set()
    for row in listed:
        if len(out) >= _REPLAY_TREE_MAX_BRANCHES:
            break
        if not isinstance(row, dict):
            continue
        sid = row.get("session_id")
        if not isinstance(sid, str) or not sid or len(sid) > 512 or sid in seen:
            continue
        seen.add(sid)
        item: dict = {"session_id": sid}
        for key in ("entries", "shared_entries"):
            value = row.get(key)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                item[key] = value
        label = row.get("label")
        if isinstance(label, str) and label.strip():
            item["label"] = label.strip()[:200]
        out.append(item)
    return out


def _replay_branch_counts(payload) -> dict | None:
    """Branch counts a mapper put on a ``mode.changed`` payload, or ``None``.

    A runtime that stores a conversation as a tree (Pi) replays the active
    branch only and says how much it left out: ``branch_points`` and
    ``entries_off_active_path``. Counts that are not whole numbers, or no
    branch point at all, yield ``None`` so the viewer shows no notice.
    ``stored`` lists the other branches the mapper stored, when it did.
    """
    if not isinstance(payload, dict):
        return None
    points = payload.get("branch_points")
    if isinstance(points, bool) or not isinstance(points, int) or points < 1:
        return None
    off = payload.get("entries_off_active_path")
    if isinstance(off, bool) or not isinstance(off, int) or off < 0:
        off = 0
    out = {"branch_points": points, "entries_off_active_path": off}
    stored = _replay_stored_branches(payload.get("branches"))
    if stored:
        out["stored"] = stored
    return out


def _build_replay_tree(session_id: str, rows: list[dict]) -> dict:
    """Group flat canonical replay-event rows into the tree the transcript
    viewer consumes. Pure function, easy to test.

    Grouping rules (see clawmetry/replay_schema.py for kind semantics):

    - ``mode.changed`` events feed the top-level ``mode`` field (latest
      value wins) — the mode chip in the UI header. A mode event whose
      payload counts conversation branches (Pi) also feeds ``branches``.
    - ``workflow.*`` events are collected into ``workflows`` at the top
      level; workflow.start creates the group, workflow.stage/end append.
    - ``agent.spawn`` / ``agent.return`` establish the delegation edges.
      An event whose ``parent_span_id`` chain reaches an ``agent.spawn``
      span belongs to that spawn (the nearest one) and is listed once,
      in that spawn's ``delegations`` entry, never in the turn's own
      ``events``. A spawn inside a delegation gets its own nested entry,
      to the depth the rows carry. Each entry lists the approvals gated
      on its events; the turn's ``approvals`` is the total for the turn,
      delegated ones included.
    - Everything else (llm.*, tool.*, thinking, approval.*, compaction)
      is a "turn" event. Turns are chunked by the ordering of
      ``llm.call``/``llm.response`` roots — one root = one turn — so a
      transcript with 12 user prompts renders as 12 turn chapters.
    """
    latest_mode = None
    latest_runtime = None
    branches = None
    workflows_by_span: dict[str, dict] = {}
    turns: list[dict] = []
    approvals_by_span: dict[str, list[dict]] = {}
    _current_turn: dict | None = None

    # Delegation ownership. A sub-agent's events point at the spawn span,
    # and the events under those (an approval on a child tool call, a
    # nested spawn's children) point further down the same chain.
    spawn_spans: set[str] = set()
    parent_of: dict[str, str] = {}
    for row in rows:
        span = row.get("span_id") or ""
        if not span:
            continue
        if (row.get("kind") or "").startswith("agent.spawn"):
            spawn_spans.add(span)
        if row.get("parent_span_id"):
            parent_of[span] = row["parent_span_id"]

    def _owner_spawn(parent: str | None) -> str | None:
        hops = 0
        while parent and hops < _REPLAY_TREE_MAX_DEPTH:
            if parent in spawn_spans:
                return parent
            parent = parent_of.get(parent)
            hops += 1
        return None

    owned_events: dict[str, list[dict]] = {}
    owned_approvals: dict[str, list[dict]] = {}

    for row in rows:
        kind = row.get("kind") or ""
        latest_runtime = row.get("runtime") or latest_runtime
        parent = row.get("parent_span_id")

        if kind == "mode.changed":
            latest_mode = row.get("mode") or latest_mode
            branches = _replay_branch_counts(row.get("payload")) or branches
            continue
        if kind.startswith("workflow."):
            root = row.get("parent_span_id") or row.get("span_id") or ""
            grp = workflows_by_span.setdefault(root, {
                "span_id": root,
                "kind": "workflow",
                "events": [],
            })
            grp["events"].append(row)
            continue
        owner = _owner_spawn(parent)
        if kind.startswith("approval."):
            if owner:
                owned_approvals.setdefault(owner, []).append(row)
                continue
            gate = row.get("parent_span_id") or row.get("span_id") or ""
            approvals_by_span.setdefault(gate, []).append(row)
            continue
        if owner:
            # Inside a delegation: listed under the spawn, not the turn.
            owned_events.setdefault(owner, []).append(row)
            continue
        # llm.*, tool.*, thinking, agent.*, compaction — turn-level events.
        # Start a new turn on every llm.call at the session root (no parent).
        if kind == "llm.call" and not parent:
            _current_turn = {
                "turn_id": row.get("span_id"),
                "events": [row],
                "delegations": [],
                "approvals": [],
            }
            turns.append(_current_turn)
        elif _current_turn is not None:
            _current_turn["events"].append(row)
        else:
            # Event before any llm.call — synthetic turn-0 bucket.
            if not turns:
                turns.append({
                    "turn_id": "turn-0",
                    "events": [],
                    "delegations": [],
                    "approvals": [],
                })
            turns[0]["events"].append(row)

    # Fold delegations into the turn that spawned them. The spawn event
    # stays in the events of whoever spawned (the turn, or the delegation
    # above); everything it owns hangs off its entry.
    def _delegation(spawn: dict, seen: frozenset) -> tuple[dict, list[dict]]:
        spawn_id = spawn.get("span_id") or ""
        events = owned_events.get(spawn_id, [])
        approvals = list(owned_approvals.get(spawn_id, []))
        total = list(approvals)
        nested = []
        seen = seen | {spawn_id}
        if len(seen) <= _REPLAY_TREE_MAX_DEPTH:
            for e in events:
                if not (e.get("kind") or "").startswith("agent.spawn"):
                    continue
                if (e.get("span_id") or "") in seen:
                    continue
                child, child_total = _delegation(e, seen)
                nested.append(child)
                total.extend(child_total)
        payload = spawn.get("payload") if isinstance(spawn.get("payload"), dict) else {}
        label = payload.get("description") or payload.get("agent_type") \
            or payload.get("subagent_type") or ""
        entry = {
            "span_id": spawn_id,
            "label": str(label)[:200],
            "child_session_id": payload.get("child_session_id"),
            "events": events,
            "delegations": nested,
            "approvals": approvals,
        }
        return entry, total

    for turn in turns:
        for e in turn["events"]:
            sid = e.get("span_id")
            # Attach approvals gated on any event in this turn.
            if sid and sid in approvals_by_span:
                turn["approvals"].extend(approvals_by_span[sid])
            if (e.get("kind") or "").startswith("agent.spawn"):
                entry, delegated = _delegation(e, frozenset())
                turn["delegations"].append(entry)
                turn["approvals"].extend(delegated)

    return {
        "session_id": session_id,
        "runtime":    latest_runtime,
        "mode":       latest_mode,
        "branches":   branches,
        "turns":      turns,
        "workflows":  list(workflows_by_span.values()),
        "row_count":  len(rows),
    }
