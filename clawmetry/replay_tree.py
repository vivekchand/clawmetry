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


def _str_field(row: dict, key: str, *, strip: bool = False) -> str:
    value = row.get(key)
    if not isinstance(value, str):
        return ""
    return value.strip() if strip else value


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
        if not isinstance(sid, str) or not sid.strip() or len(sid) > 512 or sid in seen:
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
    if rows is None or isinstance(rows, (str, bytes, bytearray, dict)):
        valid_rows: list[dict] = []
    else:
        try:
            valid_rows = [r for r in rows if isinstance(r, dict)]
        except TypeError:
            valid_rows = []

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
    workflow_spans: set[str] = set()
    all_spans: set[str] = set()
    parent_of: dict[str, str] = {}
    for row in valid_rows:
        span = _str_field(row, "span_id")
        if not span:
            continue
        all_spans.add(span)
        kind = _str_field(row, "kind")
        if kind.startswith("agent.spawn"):
            spawn_spans.add(span)
        elif kind.startswith("workflow."):
            workflow_spans.add(span)
        parent = _str_field(row, "parent_span_id")
        if parent and parent != span:
            parent_of[span] = parent

    def _owner_spawn(span: str, parent: str) -> str | None:
        hops = 0
        visited: set[str] = {span} if span else set()
        cur = parent
        while cur and cur not in visited and hops < _REPLAY_TREE_MAX_DEPTH:
            if cur in spawn_spans:
                return cur
            visited.add(cur)
            cur = parent_of.get(cur) or ""
            hops += 1
        return None

    def _workflow_root(span: str, parent: str) -> str:
        cur = span
        visited: set[str] = set()
        hops = 0
        while cur and cur not in visited and hops < _REPLAY_TREE_MAX_DEPTH:
            visited.add(cur)
            anc = parent_of.get(cur) or (parent if cur == span else "")
            if anc and anc in workflow_spans and anc not in visited:
                cur = anc
                hops += 1
                continue
            break
        if cur:
            if cur == span and parent and parent != span and parent not in all_spans:
                return parent
            return cur
        return parent or ""

    owned_events: dict[str, list[dict]] = {}
    owned_approvals: dict[str, list[dict]] = {}

    for row in valid_rows:
        kind = _str_field(row, "kind")
        runtime = _str_field(row, "runtime", strip=True)
        if runtime:
            latest_runtime = runtime
        span = _str_field(row, "span_id")
        raw_parent = _str_field(row, "parent_span_id")
        parent = raw_parent if raw_parent and raw_parent != span else ""

        if kind == "mode.changed":
            latest_mode = row.get("mode") or latest_mode
            branches = _replay_branch_counts(row.get("payload")) or branches
            continue
        if kind.startswith("workflow."):
            root = _workflow_root(span, parent)
            grp = workflows_by_span.setdefault(root, {
                "span_id": root,
                "kind": "workflow",
                "events": [],
            })
            grp["events"].append(row)
            continue
        owner = _owner_spawn(span, parent)
        if kind.startswith("approval."):
            if owner:
                owned_approvals.setdefault(owner, []).append(row)
                continue
            gate = parent or span or ""
            approvals_by_span.setdefault(gate, []).append(row)
            continue
        if owner:
            # Inside a delegation: listed under the spawn, not the turn.
            owned_events.setdefault(owner, []).append(row)
            continue
        # llm.*, tool.*, thinking, agent.*, compaction: turn-level events.
        # Start a new turn on every llm.call at the session root (no parent).
        if kind == "llm.call" and not parent:
            _current_turn = {
                "turn_id": span or None,
                "events": [row],
                "delegations": [],
                "approvals": [],
            }
            turns.append(_current_turn)
        elif _current_turn is not None:
            _current_turn["events"].append(row)
        else:
            # Event before any llm.call: synthetic turn-0 bucket.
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
        spawn_id = _str_field(spawn, "span_id")
        events = owned_events.get(spawn_id, []) if spawn_id else []
        approvals = list(owned_approvals.get(spawn_id, [])) if spawn_id else []
        total = list(approvals)
        nested = []
        nested_seen: set[str] = set()
        next_seen = seen | ({spawn_id} if spawn_id else set())
        if len(next_seen) <= _REPLAY_TREE_MAX_DEPTH:
            for e in events:
                if not _str_field(e, "kind").startswith("agent.spawn"):
                    continue
                child_id = _str_field(e, "span_id")
                if child_id and (child_id in next_seen or child_id in nested_seen):
                    continue
                if child_id:
                    nested_seen.add(child_id)
                child, child_total = _delegation(e, next_seen)
                nested.append(child)
                total.extend(child_total)
        payload = spawn.get("payload") if isinstance(spawn.get("payload"), dict) else {}
        label = ""
        for field in ("description", "agent_type", "subagent_type"):
            cand = payload.get(field)
            if isinstance(cand, str) and cand.strip():
                label = cand.strip()[:200]
                break
        raw_child_sid = payload.get("child_session_id")
        child_sid = (
            raw_child_sid.strip()
            if isinstance(raw_child_sid, str) and raw_child_sid.strip()
            else None
        )
        entry = {
            "span_id": spawn_id,
            "label": label,
            "child_session_id": child_sid,
            "events": events,
            "delegations": nested,
            "approvals": approvals,
        }
        return entry, total

    attached_approval_gates: set[str] = set()
    attached_spawns: set[str] = set()
    for turn in turns:
        for e in turn["events"]:
            sid = _str_field(e, "span_id")
            # Attach approvals gated on any event in this turn.
            if sid and sid in approvals_by_span and sid not in attached_approval_gates:
                attached_approval_gates.add(sid)
                turn["approvals"].extend(approvals_by_span[sid])
            if _str_field(e, "kind").startswith("agent.spawn"):
                if sid and sid in attached_spawns:
                    continue
                if sid:
                    attached_spawns.add(sid)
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
        "row_count":  len(valid_rows),
    }
