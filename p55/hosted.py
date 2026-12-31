"""Hosted P53 factory. Provisioning and administration are deliberately separate."""
from functools import partial
import os
from pathlib import Path
import re
from urllib.parse import urlsplit
from uuid import UUID

from cachelib.file import FileSystemCache
from psycopg2 import connect
from psycopg2.extensions import parse_dsn

from p51.runtime import OwnerStore
from p51.web import SupabaseIdentity
from p53.application import create_application
from p53.market import Market, inventory

ROOT = Path(__file__).resolve().parents[1]
WEB_ROLE = 'p55_web'
LEGACY_PROJECTS = {'mtncfdbxsjhusywkddwi', 'ncvsoualkzucdeyxgtih'}
TABLES = ('accounts', 'assets', 'budgets', 'categories', 'exchange_rates', 'expenses',
          'holdings', 'income', 'transactions')


def load_owner(env, *, connect_db=connect):
    project = env['P55_PROJECT_REF']
    if not re.fullmatch(r'[a-z]{20}', project) or project in LEGACY_PROJECTS:
        raise ValueError('Use a separately provisioned successor project.')
    owner = str(UUID(env['P55_AUTH_OWNER_ID']))
    dsn = parse_dsn(env['P55_DATABASE_DSN'])
    required = {'user', 'password', 'host', 'port', 'dbname', 'sslmode', 'sslrootcert'}
    if set(dsn) != required or not all(dsn.values()) or dsn['sslmode'] != 'verify-full':
        raise ValueError('Use a pinned CA and explicit verify-full database settings.')
    role = WEB_ROLE
    direct = dsn['host'] == f'db.{project}.supabase.co' and dsn['user'] == role
    pooled = re.fullmatch(r'aws-[0-9]+-[a-z0-9-]+\.pooler\.supabase\.com', dsn['host']) and (
        dsn['user'] == f'{role}.{project}')
    if not (direct or pooled) or dsn['port'] != '5432' or dsn['dbname'] != 'postgres':
        raise ValueError('Use the successor project direct or session endpoint with its runtime role.')
    store = OwnerStore('p51_ledger_53', role, partial(connect_db, **dsn, gssencmode='disable', connect_timeout=5))
    source = {table: {} for table in TABLES}
    with store.open() as db:
        bindings = db.execute('SELECT auth_owner FROM p55_owner_binding').fetchall()
        if bindings != [(owner,)]:
            raise ValueError('Configured Supabase Auth owner does not match the restored owner binding.')
        for table, key, row in db.execute('SELECT relation,source_id,payload FROM p53_source'):
            source[table][key] = row
    if sum(map(len, source.values())) != 267:
        raise ValueError('The accepted source archive is incomplete.')
    return project, owner, store, source


def settings(env):
    origin = env['P55_ORIGIN']
    url = urlsplit(origin)
    if (url.scheme != 'https' or not url.hostname or url.username or url.password
            or url.path or url.query or url.fragment or url.netloc != url.hostname):
        raise ValueError('Use the approved HTTPS origin.')
    secret = env['P55_SESSION_SECRET']
    if len(secret) < 32:
        raise ValueError('Use a random session secret of at least 32 characters.')
    session_dir = Path(env['P55_SESSION_DIR']).resolve()
    if session_dir.is_relative_to(ROOT):
        raise ValueError('The session directory must be outside the release.')
    return origin, secret, session_dir


def web():
    project, owner, store, source = load_owner(os.environ)
    origin, secret, session_dir = settings(os.environ)
    session_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    key = os.environ['P55_SUPABASE_PUBLISHABLE_KEY']
    if not key.startswith('sb_publishable_'):
        raise ValueError('Use the successor project publishable key.')
    identity = SupabaseIdentity(f'https://{project}.supabase.co', key)
    market = Market(store, inventory(source))
    return create_application(store, {}, {'gaps': [
        'Cash tracking starts when a verified cash baseline is entered.',
        'Historical returns require independently evidenced valuation and flow coverage.',
    ]}, 267, None, None, None, source, market, owner=owner, origin=origin, identity=identity,
        secret=secret, cache=FileSystemCache(str(session_dir), mode=0o600))

