"""Execute the integrated P50 ledger on separate PostgreSQL owner schemas."""
from contextlib import contextmanager
from dataclasses import dataclass
from functools import partial
from pathlib import Path
import re
import secrets
import sqlite3
from typing import Callable

from flask import abort, g, request, session
import psycopg2
from psycopg2 import sql
from psycopg2.extensions import connection


class LedgerConnection:
    """Adapt the fixed P50 statement vocabulary to PostgreSQL."""

    def __init__(self, raw):
        self.raw = raw

    def execute(self, statement, parameters=()):
        statement = statement.replace('?', '%s')
        receipt = 'insert or ignore into create_submissions values'
        if statement.startswith(receipt):
            statement = statement.replace(receipt, 'insert into create_submissions values', 1)
            statement += ' on conflict (page, token) do nothing'
        generated = statement.startswith('insert into records(')
        if generated:
            statement += ' returning id'
        if statement.endswith('and id!=%s') and parameters[-1] == 'new':
            statement = statement.removesuffix('and id!=%s')
            parameters = parameters[:-1]
        cursor = self.raw.cursor()
        try:
            cursor.execute(statement, parameters)
        except psycopg2.IntegrityError as exc:
            cursor.close()
            # P50's rollback-aware validation catches this exception type.
            raise sqlite3.IntegrityError('Ledger constraint rejected the posting') from exc
        if generated:
            identity, = cursor.fetchone()
            cursor.close()
            return InsertedRecord(identity)
        return cursor

    def executemany(self, statement, parameters):
        with self.raw.cursor() as cursor:
            cursor.executemany(statement.replace('?', '%s'), parameters)

    def __enter__(self):
        return self

    def __exit__(self, kind, _exc, _traceback):
        if kind is None:
            self.raw.commit()
        else:
            self.raw.rollback()


@dataclass(frozen=True)
class InsertedRecord:
    lastrowid: int


@dataclass(frozen=True)
class OwnerStore:
    schema: str
    role: str
    connect: Callable[[], connection]

    def __post_init__(self):
        for name in (self.schema, self.role):
            if not re.fullmatch(r'[a-z][a-z0-9_]{0,62}', name) or name.startswith('pg_') or name == 'public':
                raise ValueError('Use a dedicated PostgreSQL schema and runtime role')

    @contextmanager
    def open(self, *, write=False):
        raw = self.connect()
        try:
            # A waiting writer uses a new snapshot after locking. Reports need one
            # consistent snapshot across all posted activity and market observations.
            raw.set_session(isolation_level='READ COMMITTED' if write else 'REPEATABLE READ',
                            readonly=not write, autocommit=False)
            with raw.cursor() as cursor:
                cursor.execute('select current_user, session_user')
                if cursor.fetchone() != (self.role, self.role):
                    raise ValueError('Unexpected PostgreSQL runtime role')
            yield self._ledger(raw, write)
        finally:
            raw.close()

    def _ledger(self, raw, write):
        # Configure the session in a separate transaction so the settings survive
        # a financial rollback. The next write transaction acquires the ledger lock.
        with raw:
            with raw.cursor() as cursor:
                cursor.execute(sql.SQL('set search_path = pg_catalog, {}, pg_temp').format(sql.Identifier(self.schema)))
                cursor.execute("set statement_timeout = '15s'")
                cursor.execute("set lock_timeout = '10s'")
                cursor.execute("set idle_in_transaction_session_timeout = '30s'")
                cursor.execute("select has_schema_privilege(current_user, %s, 'USAGE')", (self.schema,))
                if not cursor.fetchone()[0]:
                    raise ValueError('Runtime role cannot use its ledger schema')
        if write:
            with raw.cursor() as cursor:
                cursor.execute('select pg_advisory_xact_lock(hashtext(%s), 51)', (self.schema,))
        return LedgerConnection(raw)


def install_owner_store(connect, index):
    """Provision a private writable ledger in the disposable cluster."""
    if type(index) is not int or index < 1:
        raise ValueError('Choose a positive ledger index')
    schema, role = f'p51_ledger_{index}', f'p51_user_{index}'
    password = secrets.token_urlsafe(32)
    admin = connect()
    try:
        with admin, admin.cursor() as cursor:
            namespace = sql.Identifier(schema)
            user = sql.Identifier(role)
            cursor.execute(sql.SQL('create role {} login noinherit password %s').format(user), (password,))
            cursor.execute(sql.SQL('create schema {}').format(namespace))
            cursor.execute(sql.SQL('revoke all on schema {} from public').format(namespace))
            cursor.execute(sql.SQL('set local search_path = {}, pg_catalog').format(namespace))
            cursor.execute(Path(__file__).with_name('runtime_v1.sql').read_text(encoding='utf-8'))
            cursor.execute(sql.SQL('grant usage on schema {} to {}').format(namespace, user))
            cursor.execute(sql.SQL('grant select, insert, update, delete on all tables in schema {} to {}').format(namespace, user))
            cursor.execute(sql.SQL('grant usage on all sequences in schema {} to {}').format(namespace, user))
    finally:
        admin.close()
    return OwnerStore(schema, role, partial(connect, role, password))


def require_form_token():
    token, supplied = session.get('local_form_token'), request.form.get('token', '')
    if not token or not secrets.compare_digest(token.encode(), supplied.encode()):
        abort(400, 'Reload the form and try again.')


def register_workflows(app, routes, owner_connections, *, defaults, authenticate=None,
                       migration_readiness=False, store_for=None):
    """Register the P50 route graph with the host's verified-owner auth boundary."""
    import preview

    for field in ('schema', 'role'):
        identities = {getattr(store, field) for store in owner_connections.values()}
        if len(identities) != len(owner_connections):
            raise ValueError('Every owner needs a distinct PostgreSQL schema and runtime role')

    if authenticate is None:
        from services.request_auth import authenticated_dashboard
        authenticate = authenticated_dashboard

    @app.context_processor
    def integrated_shell():
        pages = [*preview.pages, 'migration-readiness'] if migration_readiness else preview.pages
        return dict(integrated=True, pages=pages, migration_readiness_available=migration_readiness)

    @authenticate
    def workflow(_client, owner, page):
        store = store_for(owner) if store_for is not None else owner_connections.get(owner)
        if store is None:
            abort(403)
        if request.method not in ('GET', 'HEAD', 'POST'):
            abort(405)
        session.setdefault('local_form_token', secrets.token_urlsafe())
        session['token'] = session['local_form_token']
        write = request.method == 'POST'
        if write:
            if page not in preview.schema and page not in preview.report.forms and page != 'market-import':
                abort(405)
            require_form_token()
        g.p49_defaults = defaults(owner)
        with store.open(write=write) as db:
            g.p49_db = db
            return preview.show(page)

    routes.update({f'/{page}': partial(workflow, page=page) for page in preview.pages})
    routes.update({'/': routes['/dashboard'], '/p49/performance': routes['/investment-performance'],
                   '/p49/reconciliation': routes['/reconciliation']})


