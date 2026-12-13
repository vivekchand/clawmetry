"""Lifetime token counters must fit repeated cached contexts.

AC-PROM-005.1: aggregate capacity cannot truncate complete native request totals.
Owned temporary-store schema fixtures only, not a native runtime proof.
"""

import pytest


@pytest.mark.parametrize("kind", ["session", "child"])
def test_aggregate_store_accepts_more_than_signed_int32(tmp_path, monkeypatch, kind):
    from clawmetry import local_store as ls

    monkeypatch.setattr(ls, "DB_PATH", tmp_path / "wide-counter.duckdb")
    store = ls.LocalStore()
    count = 4_000_000_000
    try:
        assert store._fetch(
            "SELECT data_type FROM information_schema.columns "
            "WHERE table_name='events' AND column_name='token_count'", []
        ) == [('INTEGER',)]
        if kind == "session":
            store.ingest_session(
                {
                    "agent_type": "openclaw",
                    "session_id": "claude_code:wide",
                    "node_id": "test-node",
                    "started_at": "2026-12-12T10:00:00+00:00",
                    "last_active_at": "2026-12-12T11:00:00+00:00",
                    "total_tokens": count,
                    "cost_usd": 0.25,
                    "metadata": {"runtime": "claude_code"},
                }
            )
            assert store._fetch(
                "SELECT total_tokens FROM sessions WHERE session_id=?",
                ["claude_code:wide"],
            ) == [(count,)]
            assert store._fetch(
                "SELECT tokens FROM rollup_session WHERE session_id=?",
                ["claude_code:wide"],
            ) == [(count,)]
        else:
            store.ingest_subagent(
                {
                    "agent_type": "openclaw",
                    "subagent_id": "claude_code:wide-child",
                    "parent_session_id": "claude_code:wide",
                    "runtime": "claude_code",
                    "spawned_at": "2026-12-12T10:00:00+00:00",
                    "token_count": count,
                    "cost_usd": 0.25,
                }
            )
            assert store._fetch(
                "SELECT token_count FROM subagents WHERE subagent_id=?",
                ["claude_code:wide-child"],
            ) == [(count,)]
    finally:
        store.stop(flush=True)
        ls.invalidate_aggregate_cache()


def _legacy_schema(connection):
    connection.execute('CREATE TABLE sessions(id INTEGER PRIMARY KEY,total_tokens INTEGER,body BLOB,updated_at BIGINT)')
    connection.execute('CREATE TABLE subagents(id INTEGER PRIMARY KEY,token_count INTEGER)')
    connection.execute("INSERT INTO sessions VALUES (1,100,'unchanged'::BLOB,123)")
    connection.execute('INSERT INTO subagents VALUES (1,200)')


def _types(connection):
    return connection.execute(
        "SELECT table_name,column_name,data_type FROM information_schema.columns "
        "WHERE (table_name='sessions' AND column_name='total_tokens') "
        "OR (table_name='subagents' AND column_name='token_count') ORDER BY table_name"
    ).fetchall()


def test_legacy_secondary_indexes_survive_widening_and_restart():
    import duckdb

    from clawmetry.aggregate_capacity import migrate_aggregate_tokens

    connection = duckdb.connect()
    _legacy_schema(connection)
    connection.execute('CREATE INDEX "owned; \' index" ON sessions((id+5))')
    connection.execute('CREATE INDEX "Expr;é" ON sessions((id+1))')
    connection.execute('CREATE INDEX child_idx ON subagents(id)')
    before = connection.execute('SELECT index_name,sql FROM duckdb_indexes() ORDER BY index_name').fetchall()
    rows = connection.execute('SELECT * FROM sessions').fetchall()
    connection.execute('BEGIN')
    assert migrate_aggregate_tokens(connection) == ['sessions', 'subagents']
    connection.execute('COMMIT')
    assert connection.execute('SELECT index_name,sql FROM duckdb_indexes() ORDER BY index_name').fetchall() == before
    assert connection.execute('SELECT * FROM sessions').fetchall() == rows
    assert all(row[2] == 'BIGINT' for row in _types(connection))
    connection.execute('UPDATE sessions SET total_tokens=4000000000')
    connection.execute('UPDATE subagents SET token_count=4000000000')
    assert migrate_aggregate_tokens(connection) == []
    with pytest.raises(duckdb.ConstraintException):
        connection.execute("INSERT INTO sessions VALUES (1,4000000000,NULL,124)")
    connection.close()


@pytest.mark.parametrize('stage', ['second_alter', 'restore'])
def test_failed_widening_rolls_back_all_types_indexes_and_rows(stage):
    import duckdb

    from clawmetry.aggregate_capacity import migrate_aggregate_tokens

    connection = duckdb.connect()
    _legacy_schema(connection)
    connection.execute('CREATE INDEX keep_idx ON sessions(id)')
    before = connection.execute('SELECT index_name,sql FROM duckdb_indexes()').fetchall()

    class FailOnce:
        def execute(self, sql, *args):
            if ((stage == 'second_alter' and sql.startswith('ALTER TABLE main.subagents'))
                    or (stage == 'restore' and sql.startswith('CREATE INDEX'))):
                raise RuntimeError('owned injected failure')
            return connection.execute(sql, *args)

        def extract_statements(self, sql):
            return connection.extract_statements(sql)

    connection.execute('BEGIN')
    with pytest.raises(RuntimeError, match='owned injected'):
        migrate_aggregate_tokens(FailOnce())
    connection.execute('ROLLBACK')
    assert all(row[2] == 'INTEGER' for row in _types(connection))
    assert connection.execute('SELECT index_name,sql FROM duckdb_indexes()').fetchall() == before
    assert connection.execute('SELECT * FROM sessions').fetchall() == [(1, 100, b'unchanged', 123)]
    connection.close()


@pytest.mark.parametrize('dependency', ['view', 'foreign_key'])
def test_unknown_dependency_refuses_without_discarding_it(dependency):
    import duckdb

    from clawmetry.aggregate_capacity import migrate_aggregate_tokens

    connection = duckdb.connect()
    _legacy_schema(connection)
    connection.execute('CREATE INDEX keep_idx ON sessions(id)')
    if dependency == 'view':
        connection.execute('CREATE VIEW keep_view AS SELECT total_tokens FROM sessions')
    else:
        connection.execute('CREATE TABLE dependent(id INTEGER REFERENCES sessions(id))')
    connection.execute('BEGIN')
    if dependency == 'view':
        with pytest.raises(RuntimeError, match='view dependency'):
            migrate_aggregate_tokens(connection)
    else:
        with pytest.raises(duckdb.DependencyException):
            migrate_aggregate_tokens(connection)
    connection.execute('ROLLBACK')
    assert all(row[2] == 'INTEGER' for row in _types(connection))
    assert connection.execute('SELECT index_name FROM duckdb_indexes()').fetchall() == [('keep_idx',)]
    connection.close()


@pytest.mark.parametrize('ddl', [
    'CREATE INDEX keep_idx ON sessions(id); SELECT 1;',
    'CREATE INDEX keep_idx ON sessions(id); -- comment',
    'CREATE TABLE keep_idx(i INTEGER);',
    'CREATE INDEX wrong_idx ON sessions(id);',
    'CREATE INDEX keep_idx ON subagents(id);',
])
def test_catalog_statement_validation_precedes_any_drop(ddl):
    import duckdb

    from clawmetry.aggregate_capacity import migrate_aggregate_tokens

    connection = duckdb.connect()
    _legacy_schema(connection)
    connection.execute('CREATE INDEX keep_idx ON sessions(id)')
    mutations = []

    class ForgedCatalog:
        def execute(self, sql, *args):
            if sql.startswith('SELECT index_oid,database_name'):
                rows = connection.execute(sql, *args).fetchall()
                return Rows([row[:5] + (ddl,) + row[6:] for row in rows])
            if sql.startswith('SELECT index_oid,database_oid'):
                rows = connection.execute(sql, *args).fetchall()
                return Rows([row[:5] + (len(ddl.encode()),) + row[6:] for row in rows])
            if sql.startswith(('DROP', 'ALTER', 'CREATE')):
                mutations.append(sql)
            return connection.execute(sql, *args)

        def extract_statements(self, sql):
            return connection.extract_statements(sql)

    class Rows:
        def __init__(self, rows):
            self.rows = rows

        def fetchall(self):
            return self.rows

    connection.execute('BEGIN')
    with pytest.raises(RuntimeError, match='index metadata'):
        migrate_aggregate_tokens(ForgedCatalog())
    assert mutations == []
    connection.execute('ROLLBACK')
    connection.close()


@pytest.mark.parametrize('definition', [
    'CREATE INDEX preserved ON sessions(total_tokens)',
    'CREATE UNIQUE INDEX preserved ON sessions((id+1))',
])
def test_unsupported_index_dependency_refuses_atomically(definition):
    import duckdb

    from clawmetry.aggregate_capacity import migrate_aggregate_tokens

    connection = duckdb.connect()
    _legacy_schema(connection)
    connection.execute(definition)
    before = connection.execute('SELECT index_name,sql FROM duckdb_indexes()').fetchall()
    connection.execute('BEGIN')
    try:
        migrate_aggregate_tokens(connection)
    except duckdb.Error:
        connection.execute('ROLLBACK')
        assert all(row[2] == 'INTEGER' for row in _types(connection))
    else:
        connection.execute('COMMIT')
        assert all(row[2] == 'BIGINT' for row in _types(connection))
    assert connection.execute('SELECT index_name,sql FROM duckdb_indexes()').fetchall() == before
    assert connection.execute('SELECT * FROM sessions').fetchall() == [(1,100,b'unchanged',123)]
    connection.close()


@pytest.mark.parametrize('bad_metadata', ['many','name','ddl','total','primary','comment','tags'])
def test_catalog_numeric_bounds_refuse_before_fetching_ddl(bad_metadata):
    import duckdb

    from clawmetry.aggregate_capacity import migrate_aggregate_tokens

    connection = duckdb.connect()
    _legacy_schema(connection)
    connection.execute('CREATE INDEX keep_idx ON sessions(id)')
    later = []

    class Rows:
        def __init__(self, rows):
            self.rows = rows

        def fetchall(self):
            return self.rows

    class OversizedCatalog:
        def execute(self, sql, *args):
            if sql.startswith('SELECT index_oid,database_oid'):
                row = list(connection.execute(sql,*args).fetchone())
                index = {'name':4,'ddl':5,'primary':6,'comment':8,'tags':9}.get(bad_metadata)
                if index is not None:
                    row[index] = {'name':1025,'ddl':65537,'primary':True,'comment':False,'tags':1}[bad_metadata]
                if bad_metadata == 'total':
                    row[5] = 20000
                return Rows([tuple(row)] * (65 if bad_metadata == 'many' else 64 if bad_metadata == 'total' else 1))
            if sql.startswith(('SELECT index_oid,database_name','DROP','ALTER','CREATE')):
                later.append(sql)
            return connection.execute(sql,*args)

    with pytest.raises(RuntimeError, match='index metadata'):
        migrate_aggregate_tokens(OversizedCatalog())
    assert later == []
    assert all(row[2] == 'INTEGER' for row in _types(connection))
    connection.close()


def test_actual_startup_failure_rolls_back_and_releases_owned_file(tmp_path, monkeypatch):
    import duckdb

    from clawmetry import aggregate_capacity as capacity
    from clawmetry import local_store as ls

    path = tmp_path / 'failed-startup.duckdb'
    monkeypatch.setattr(ls, 'DB_PATH', path)
    original = capacity.migrate_aggregate_tokens
    # Build an owned legacy-capacity fixture with the complete real schema.
    with monkeypatch.context() as setup:
        setup.setattr(ls, '_DDL', [sql.replace('total_tokens    BIGINT DEFAULT 0',
                                              'total_tokens    INTEGER DEFAULT 0').replace(
            'token_count       BIGINT DEFAULT 0', 'token_count       INTEGER DEFAULT 0')
            for sql in ls._DDL])
        setup.setattr(capacity, 'migrate_aggregate_tokens', lambda connection: [])
        store = ls.LocalStore()
        store.stop(flush=True)
    connection = duckdb.connect(str(path))
    indexes = connection.execute('SELECT index_name,sql FROM duckdb_indexes() ORDER BY index_name').fetchall()
    connection.close()
    assert capacity.migrate_aggregate_tokens is original
    monkeypatch.setitem(capacity._ALTER, 'subagents', 'ALTER TABLE main.subagents INVALID')
    with pytest.raises(duckdb.Error):
        ls.LocalStore()
    # A real second connection succeeds immediately after failed startup.
    connection = duckdb.connect(str(path))
    assert all(row[2] == 'INTEGER' for row in _types(connection))
    assert connection.execute('SELECT index_name,sql FROM duckdb_indexes() ORDER BY index_name').fetchall() == indexes
    connection.close()


@pytest.mark.parametrize('bad_type', ['DOUBLE', 'UBIGINT', 'VARCHAR'])
def test_unsupported_aggregate_type_never_changes_other_column(bad_type):
    import duckdb

    from clawmetry.aggregate_capacity import migrate_aggregate_tokens

    connection = duckdb.connect()
    _legacy_schema(connection)
    connection.execute('ALTER TABLE subagents ALTER COLUMN token_count TYPE ' + bad_type)
    connection.execute('BEGIN')
    with pytest.raises(RuntimeError, match='schema is unsupported'):
        migrate_aggregate_tokens(connection)
    assert _types(connection)[0][2] == 'INTEGER'
    connection.execute('ROLLBACK')
    connection.close()
