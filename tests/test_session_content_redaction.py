"""Session content is scrubbed before storage and returned reads.

AC-PROM-017.1: session content redaction, opt-out and bounded legacy repair.

Canaries in this file are fabricated. No credential or network service is used.
"""
import json
from pathlib import Path

import pytest

from clawmetry import local_store as ls, redaction

SECRET = 'ghp_' + 'A' * 40


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(ls, 'DB_PATH', Path(tmp_path/'sessions.duckdb'))
    monkeypatch.delenv('CLAWMETRY_REDACT', raising=False)
    monkeypatch.setenv('CLAWMETRY_REDACT_PII', '0')
    st = ls.LocalStore()
    yield st
    st.stop()


def row(st, sid='safe'):
    return st._conn.execute(
        'SELECT title, metadata, intent, cwd, git_branch FROM sessions WHERE session_id=?', [sid]
    ).fetchone()


@pytest.mark.parametrize('metadata', [
    {'note': SECRET, 'nested': [{'api_key': 'synthetic-credential'}], 'input_tokens': 123},
    json.dumps({'note': SECRET, 'api_key': 'synthetic-credential'}),
    json.dumps({'note': SECRET}).encode(),
], ids=['mapping', 'json', 'bytes'])
def test_single_and_batch_scrub_persisted_content(store, metadata):
    original = {'session_id': 'safe', 'agent_type': 'codex',
                'title': 'Task '+SECRET, 'intent': SECRET, 'metadata': metadata,
                'cwd': '/tmp/'+SECRET, 'git_branch': 'task/'+SECRET,
                'total_tokens': 123, 'cost_usd': 0.125}
    store.ingest_session(original)
    assert SECRET not in str(row(store))
    assert SECRET in str(original), 'the caller record must not be changed'
    clone = dict(original, session_id='batch')
    store.ingest_sessions_batch([clone])
    assert SECRET not in str(row(store, 'batch'))
    assert store._conn.execute('SELECT total_tokens,cost_usd FROM sessions WHERE session_id=?', ['safe']).fetchone() == (123, 0.125)
    encoded = json.dumps(store.query_sessions_table(), default=str)
    assert SECRET not in encoded
    if isinstance(metadata, dict):
        persisted = ls._from_blob(row(store)[1])
        assert persisted['input_tokens'] == 123
        assert persisted['nested'][0]['api_key'] != 'synthetic-credential'


def test_failure_and_oversize_withhold_instead_of_storing_raw(store, monkeypatch):
    monkeypatch.setattr(redaction, '_MAX_SCAN', 64)
    store.ingest_session({'session_id':'safe', 'title':'x'*65+SECRET,
                          'metadata': {'note': 'x'*65+SECRET}})
    assert SECRET not in str(row(store))
    assert redaction.WITHHELD_TOO_LARGE in str(row(store))
    def fail(*args, **kwargs):
        raise ValueError('inert scanner failure')
    monkeypatch.setattr(redaction, '_scrub_text', fail)
    store.ingest_session({'session_id':'failure', 'title':SECRET, 'metadata':{'note':SECRET}})
    assert SECRET not in str(row(store, 'failure'))
    assert redaction.WITHHELD_ERROR in str(row(store, 'failure'))


def test_opt_out_and_reenable_cannot_reuse_an_unsafe_cache(store, monkeypatch):
    payload = {'session_id':'safe', 'title':SECRET, 'intent':SECRET, 'metadata':{'note':SECRET}}
    monkeypatch.setenv('CLAWMETRY_REDACT','0')
    store.ingest_session(payload)
    assert SECRET in str(row(store))
    monkeypatch.setenv('CLAWMETRY_REDACT','1')
    store.ingest_session(payload)
    assert SECRET not in str(row(store))
    assert store.ingest_sessions_batch([payload]) == 0


def test_repair_is_bounded_and_keeps_identity_and_metrics(store):
    for i in range(3):
        store._conn.execute(
            'INSERT INTO sessions(agent_type,session_id,title,metadata,intent,total_tokens,cost_usd,updated_at) VALUES (?,?,?,?,?,?,?,?)',
            ['codex',str(i),SECRET,json.dumps({'note':SECRET}).encode(),SECRET,123,0.125,7])
    first = store.rescrub_sessions(limit=2)
    assert first['processed'] == 2
    assert first['remaining'] == 1
    assert store.rescrub_sessions(limit=2)['remaining'] == 0
    assert SECRET not in str(store._conn.execute('SELECT title,metadata,intent FROM sessions').fetchall())
    assert store._conn.execute('SELECT session_id,total_tokens,cost_usd,updated_at FROM sessions ORDER BY session_id').fetchall() == [(str(i),123,0.125,7) for i in range(3)]
    assert store.rescrub_sessions(limit=2)['processed'] == 0


def test_restart_repairs_existing_rows_before_first_reads(store):
    store._conn.execute(
        'INSERT INTO sessions(agent_type,session_id,title,metadata,intent,updated_at) VALUES (?,?,?,?,?,?)',
        ['codex','legacy',SECRET,json.dumps({'note':SECRET}).encode(),SECRET,7])
    store.stop()
    reopened = ls.LocalStore()
    try:
        assert SECRET not in str(row(reopened,'legacy'))
        assert SECRET not in json.dumps(reopened.query_sessions_table(),default=str)
    finally:
        reopened.stop()


def test_disabled_repair_preserves_explicit_raw_capture(store, monkeypatch):
    monkeypatch.setenv('CLAWMETRY_REDACT','0')
    store.ingest_session({'session_id':'safe','title':SECRET})
    result=store.rescrub_sessions(limit=2)
    assert result['skipped'] is True
    assert SECRET in str(row(store))


def test_migration_transaction_failure_does_not_mark_raw_rows_done(store, monkeypatch):
    store._conn.execute(
        'INSERT INTO sessions(agent_type,session_id,title,updated_at) VALUES (?,?,?,?)',
        ['codex','legacy',SECRET,7])
    original = redaction.redact_session
    def fail(*args, **kwargs):
        raise RuntimeError('inert failure before write')
    monkeypatch.setattr(redaction, 'redact_session', fail)
    with pytest.raises(RuntimeError):
        store.rescrub_sessions(limit=2)
    monkeypatch.setattr(redaction,'redact_session',original)
    assert store.rescrub_sessions(limit=2)['processed'] == 1
    assert SECRET not in str(row(store,'legacy'))


def test_large_and_deep_json_metadata_never_escapes_the_content_policy(store, monkeypatch):
    monkeypatch.setattr(redaction, '_MAX_SCAN', 64)
    store.ingest_session({'session_id':'safe', 'metadata':json.dumps({'note':'x'*65+SECRET})})
    assert SECRET not in str(row(store))
    assert redaction.WITHHELD_TOO_LARGE in str(row(store))
    monkeypatch.setattr(redaction, '_MAX_SCAN', 1_000_000)
    deep = '['*2000 + json.dumps(SECRET) + ']'*2000
    store.ingest_session({'session_id':'deep', 'metadata':deep})
    assert SECRET not in str(row(store,'deep'))


def test_legacy_read_guard_covers_rows_waiting_for_bounded_repair(store):
    store._conn.execute(
        'INSERT INTO sessions(agent_type,session_id,title,metadata,updated_at) VALUES (?,?,?,?,?)',
        ['codex','waiting',SECRET,json.dumps({'note':SECRET}).encode(),7])
    assert SECRET not in json.dumps(store.query_sessions_table(), default=str)


def test_legacy_search_eval_and_join_projections_obey_the_same_policy(store):
    store._conn.execute(
        'INSERT INTO sessions(agent_type,session_id,title,metadata,intent,eval_reason,eval_score,updated_at) '
        'VALUES (?,?,?,?,?,?,?,?)',
        ['codex','waiting',SECRET,json.dumps({'note':SECRET}).encode(),SECRET,SECRET,0.5,7])
    assert SECRET not in json.dumps(store.query_search(q='ghp'), default=str)
    assert SECRET not in json.dumps(store.query_recent_evals(), default=str)
    assert SECRET not in str(store._fetch(
        'SELECT s.intent,s.metadata,ANY_VALUE(s.title) FROM sessions s GROUP BY s.intent,s.metadata', []))
    assert SECRET not in str(store._fetch('SELECT title,metadata,intent,eval_reason FROM sessions',[]))
    assert store._fetch('SELECT session_id,eval_score FROM sessions',[]) == [('waiting',0.5)]


def test_projection_guard_preserves_explicit_raw_capture(store, monkeypatch):
    monkeypatch.setenv('CLAWMETRY_REDACT','0')
    store.ingest_session({'session_id':'safe', 'title':SECRET})
    assert SECRET in json.dumps(store.query_sessions_table(),default=str)
    assert SECRET in str(store._fetch('SELECT title FROM sessions', []))


def test_secret_bearing_metadata_keys_are_also_scrubbed(store):
    store.ingest_session({'session_id':'safe', 'metadata':{SECRET: {'safe':SECRET}}})
    assert SECRET not in str(row(store))
    assert SECRET not in str(store._fetch('SELECT metadata FROM sessions', []))


def test_repair_scrubs_materialized_titles_and_preserves_rollup_metrics(store, monkeypatch):
    monkeypatch.setenv('CLAWMETRY_REDACT','0')
    store.ingest_session({'session_id':'safe', 'agent_type':'codex', 'title':SECRET,
        'started_at':'2026-12-12T12:00:00Z','last_active_at':'2026-12-12T12:01:00Z',
        'total_tokens':123,'cost_usd':0.125})
    assert SECRET in str(store._conn.execute('SELECT title FROM rollup_session').fetchall())
    monkeypatch.setenv('CLAWMETRY_REDACT','1')
    result = store.rescrub_sessions(limit=1)
    assert result['remaining'] == 0
    assert SECRET not in str(store._conn.execute('SELECT title FROM rollup_session').fetchall())
    assert store._conn.execute('SELECT tokens,cost_usd FROM rollup_session').fetchall() == [(123,0.125)]


def test_bounded_repair_covers_orphaned_legacy_rollups(store):
    for i in range(3):
        store._conn.execute('INSERT INTO rollup_session(session_id,runtime,title,tokens) VALUES (?,?,?,?)',
                            [str(i),'codex',SECRET,123])
    result = store.rescrub_sessions(limit=2)
    assert result['processed'] == 2 and result['remaining'] == 1
    assert store.rescrub_sessions(limit=2)['remaining'] == 0
    assert SECRET not in str(store._conn.execute('SELECT title FROM rollup_session').fetchall())
    assert store._conn.execute('SELECT SUM(tokens) FROM rollup_session').fetchone()[0] == 369


def test_eval_content_is_scrubbed_at_write_repair_and_aliased_reads(store, monkeypatch):
    store.ingest_session({'session_id':'safe'})
    store.persist_eval_score(session_id='safe',score=0.5,reason=SECRET,
                             judge_model='test-model',scored_at=7,rubric=SECRET)
    store.persist_faithfulness_score(session_id='safe',score=0.5,detail=SECRET,scored_at=7)
    sql='SELECT eval_reason,eval_rubric,faithfulness_detail FROM sessions'
    assert SECRET not in str(store._conn.execute(sql).fetchall())
    store._conn.execute('UPDATE sessions SET eval_reason=?,eval_rubric=?,faithfulness_detail=?,redaction_version=0',
                        [SECRET,SECRET,SECRET])
    assert SECRET not in str(store._fetch('SELECT eval_reason AS why,eval_rubric AS explanation FROM sessions',[]))
    store.rescrub_sessions(limit=2)
    assert SECRET not in str(store._conn.execute(sql).fetchall())
    assert store._conn.execute('SELECT eval_score,faithfulness_score,eval_scored_at FROM sessions').fetchone() == (0.5,0.5,7)


def test_reupgrade_checks_content_even_when_an_old_writer_keeps_new_markers(store):
    store.ingest_session({'session_id':'safe', 'title':'safe'})
    # Older released writers do not know redaction_version, so an UPDATE
    # leaves it intact. Reproduced separately using the exact 0.12.960 wheel.
    store._conn.execute('UPDATE sessions SET title=?,eval_reason=?',[SECRET,SECRET])
    store._conn.execute('UPDATE rollup_session SET title=?,redaction_version=?',
                        [SECRET,redaction.SESSION_REDACTION_VERSION])
    store.stop()
    reopened = ls.LocalStore()
    try:
        assert SECRET not in str(row(reopened))
        result = reopened.sweep_session_content(cursor=reopened._session_redaction_cursor)
        assert result['pending'] is False
        assert SECRET not in str(reopened._conn.execute('SELECT title FROM rollup_session').fetchall())
    finally:
        reopened.stop()


def test_upgrade_sweep_is_bounded_and_preserves_safe_row_deduplication(store):
    for i in range(5):
        store.ingest_session({'session_id':str(i),'title':'safe','metadata':{'count':i}})
    before=store._conn.execute('SELECT session_id,content_hash,updated_at FROM sessions ORDER BY session_id').fetchall()
    cursor=None
    for _ in range(10):
        result=store.sweep_session_content(cursor=cursor,limit=2)
        cursor=result['cursor']
        if not result['pending']:
            break
    else:
        pytest.fail('bounded sweep did not complete')
    after=store._conn.execute('SELECT session_id,content_hash,updated_at FROM sessions ORDER BY session_id').fetchall()
    assert after == before
    assert store.ingest_sessions_batch([{'session_id':str(i),'title':'safe','metadata':{'count':i}} for i in range(5)]) == 0
