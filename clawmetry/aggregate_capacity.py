"""Widen lifetime aggregate counters without changing per-request contracts."""

from __future__ import annotations

import re

_COLUMNS = (("sessions", "total_tokens"), ("subagents", "token_count"))
_ALTER = {
    "sessions": "ALTER TABLE main.sessions ALTER COLUMN total_tokens TYPE BIGINT",
    "subagents": "ALTER TABLE main.subagents ALTER COLUMN token_count TYPE BIGINT",
}
_MAX_INDEXES = 64
_MAX_IDENTIFIER = 1024
_MAX_DDL = 64 * 1024
_MAX_ALL_DDL = 1024 * 1024
_IDENTIFIER = r'(?:"(?:[^"]|"")*"|[A-Za-z_][A-Za-z0-9_$]*)'
_QUALIFIED = _IDENTIFIER + r'(?:\s*\.\s*' + _IDENTIFIER + r'){0,2}'
_HEADER = re.compile(
    r'\ACREATE\s+(?P<unique>UNIQUE\s+)?INDEX\s+(?P<index>' + _QUALIFIED
    + r')\s+ON\s+(?P<table>' + _QUALIFIED + r')\s*\(', re.IGNORECASE,
)
_INDEX_FILTER = (
    "database_name=current_database() AND schema_name='main' "
    "AND table_name IN (?,?)"
)


def _refuse():
    raise RuntimeError("aggregate token index metadata is unsupported")


def _parts(name):
    return [part[1:-1].replace('""', '"') if part.startswith('"') else part.lower()
            for part in re.findall(_IDENTIFIER, name)]


def _target_matches(parts, database, schema, name):
    return parts in ([name], [schema, name], [database, schema, name])


def _plain_statement(sql):
    """Reject comments or a second SQL tail without misreading quoted names."""
    quote = None
    index = 0
    while index < len(sql):
        char = sql[index]
        if quote:
            if char == quote:
                if index + 1 < len(sql) and sql[index + 1] == quote:
                    index += 2
                    continue
                quote = None
        elif char in ('"', "'"):
            quote = char
        elif sql.startswith('--', index) or sql.startswith('/*', index):
            return False
        elif char == ';':
            return not sql[index + 1:].strip()
        index += 1
    return quote is None


def _preserved_indexes(connection, tables):
    """Preflight numeric sizes before fetching bounded engine-generated SQL."""
    parameters = [tables[0], tables[-1]]
    numeric = connection.execute(
        "SELECT index_oid,database_oid,schema_oid,table_oid,"
        "octet_length(encode(index_name)),octet_length(encode(sql)),"
        "is_primary,is_unique,comment IS NULL,cardinality(tags) "
        "FROM duckdb_indexes() WHERE " + _INDEX_FILTER + " ORDER BY index_oid LIMIT 65",
        parameters,
    ).fetchall()
    if len(numeric) > _MAX_INDEXES:
        _refuse()
    total = 0
    for row in numeric:
        oid, database_oid, schema_oid, table_oid, name_size, ddl_size, primary, unique, no_comment, tags = row
        if (any(type(value) is not int or value < 0 for value in
                (oid, database_oid, schema_oid, table_oid, name_size, ddl_size, tags))
                or not 1 <= name_size <= _MAX_IDENTIFIER or not 1 <= ddl_size <= _MAX_DDL
                or primary is not False or type(unique) is not bool
                or no_comment is not True or tags != 0):
            _refuse()
        total += ddl_size
    if total > _MAX_ALL_DDL:
        _refuse()
    if not numeric:
        return []
    # Catalog ownership is tied to actual base-table OIDs, not SQL name guesses.
    owners = set(connection.execute(
        "SELECT database_oid,schema_oid,table_oid FROM duckdb_tables() "
        "WHERE database_name=current_database() AND schema_name='main' "
        "AND table_name IN (?,?) AND NOT internal AND NOT temporary", parameters,
    ).fetchall())
    if any((row[1], row[2], row[3]) not in owners for row in numeric):
        _refuse()
    ids = [row[0] for row in numeric]
    rows = connection.execute(
        "SELECT index_oid,database_name,schema_name,index_name,table_name,sql,is_unique "
        "FROM duckdb_indexes() WHERE " + _INDEX_FILTER + " AND index_oid IN ("
        + ','.join('?' for _ in ids) + ") ORDER BY index_oid", parameters + ids,
    ).fetchall()
    if len(rows) != len(numeric):
        _refuse()
    result = []
    for row, bounds in zip(rows, numeric):
        oid, database, schema, name, table, sql, unique = row
        if (oid != bounds[0] or not all(isinstance(value, str) for value in
                                      (database, schema, name, table, sql))
                or schema != 'main' or table not in tables or unique != bounds[7]
                or len(name.encode('utf-8')) != bounds[4]
                or len(sql.encode('utf-8')) != bounds[5]):
            _refuse()
        statements = connection.extract_statements(sql)
        header = _HEADER.match(sql)
        if (len(statements) != 1 or statements[0].type.name != 'CREATE'
                or not header or not _plain_statement(sql)
                or bool(header.group('unique')) != unique
                or not _target_matches(_parts(header.group('index')), database, schema, name)
                or not _target_matches(_parts(header.group('table')), database, schema, table)):
            _refuse()
        # Only trusted metadata identifiers are quoted; no value is interpolated raw.
        quoted = '.'.join('"' + value.replace('"', '""') + '"' for value in (schema, name))
        result.append((quoted, sql))
    return result


def migrate_aggregate_tokens(connection):
    """Use the caller's owning startup transaction; never commit or read bodies.

    All types and secondary index definitions are checked before either ALTER.
    Unknown dependencies refuse. The caller must roll back on every failure,
    including failed index recreation; already widened columns are not narrowed.
    """
    rows = connection.execute(
        "SELECT table_name,column_name,data_type FROM information_schema.columns "
        "WHERE table_catalog=current_database() AND table_schema='main' AND "
        "((table_name=? AND column_name=?) OR (table_name=? AND column_name=?))",
        [value for pair in _COLUMNS for value in pair],
    ).fetchall()
    types = {(table, column): kind for table, column, kind in rows}
    if set(types) != set(_COLUMNS) or any(
        kind not in ("INTEGER", "BIGINT") for kind in types.values()
    ):
        raise RuntimeError("aggregate token capacity schema is unsupported")
    changed = [table for table, column in _COLUMNS if types[table, column] == 'INTEGER']
    if not changed:
        return []
    # DuckDB does not expose a complete ordinary-view dependency catalogue.
    # Refuse unknown user views rather than change their effective result schema.
    if connection.execute(
        "SELECT count(*) FROM duckdb_views() WHERE database_name=current_database() "
        "AND NOT internal"
    ).fetchone()[0]:
        raise RuntimeError("aggregate token view dependency is unsupported")
    indexes = _preserved_indexes(connection, changed)
    for name, _ in indexes:
        connection.execute('DROP INDEX ' + name)
    for table in changed:
        connection.execute(_ALTER[table])
    for _, sql in indexes:
        connection.execute(sql)
    return changed
