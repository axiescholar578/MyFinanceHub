"""Successor-only web entry point for the separately packaged multi-user candidate."""
import os
from contextlib import closing
from functools import partial

from cachelib.file import FileSystemCache
from psycopg2 import connect
from psycopg2.extensions import parse_dsn

from p51.web import SupabaseIdentity
from p55.hosted import load_owner, settings
from p55.multi_application import Tenant, application

PROJECT = 'efdjnbvoigopnakyojhs'
POOLER = 'aws-1-ap-northeast-2.pooler.supabase.com'
ONBOARDING_ROLE = 'p55_onboarding'


def opener(env):
    dsn = parse_dsn(env['P55_ONBOARDING_DSN'])
    required = {'host', 'port', 'dbname', 'user', 'password', 'sslmode', 'sslrootcert'}
    if set(dsn) != required or not all(dsn.values()):
        raise ValueError('Use explicit successor connection settings and its CA.')
    if (env['P55_PROJECT_REF'] != PROJECT or dsn['host'] != POOLER or dsn['port'] != '5432'
            or dsn['dbname'] != 'postgres' or dsn['sslmode'] != 'verify-full'
            or dsn['user'] != f'{ONBOARDING_ROLE}.{PROJECT}'):
        raise ValueError('Use the approved successor Session pooler and onboarding role.')

    def connect_role(role, password):
        options = dict(dsn, user=f'{role}.{PROJECT}', password=password)
        db = connect(**options, gssencmode='disable', connect_timeout=5)
        try:
            with db.cursor() as cursor:
                cursor.execute("""SELECT current_user, session_user, ssl
                                 FROM pg_catalog.pg_stat_ssl WHERE pid=pg_backend_pid()""")
                if cursor.fetchone() != (role, role, True):
                    raise ValueError('Runtime role or database-side TLS did not verify.')
            db.rollback()
            return db
        except Exception:
            db.close()
            raise

    return partial(connect_role, ONBOARDING_ROLE, dsn['password']), connect_role


def web():
    from p55.multi_auth import register_auth_routes
    from p55.tenants import TenantProvisioner

    env = os.environ
    origin, secret, session_dir = settings(env)
    session_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    onboarding, connect_role = opener(env)
    key = env['P55_SUPABASE_PUBLISHABLE_KEY']
    if not key.startswith('sb_publishable_'):
        raise ValueError('Use the successor publishable key.')
    identity = SupabaseIdentity(f'https://{PROJECT}.supabase.co', key)
    provisioner = TenantProvisioner(onboarding, connect_role, bytes.fromhex(env['P55_TENANT_SECRET']))
    inherited_owner = None
    inherited_tenant = None
    if env.get('P55_AUTH_OWNER_ID') or env.get('P55_DATABASE_DSN'):
        legacy_dsn = parse_dsn(env['P55_DATABASE_DSN'])
        if legacy_dsn.get('host') != POOLER:
            raise ValueError('Use the approved successor Session pooler for the imported ledger.')
        _, inherited_owner, store, source = load_owner(
            env, connect_db=lambda **_options: connect_role('p55_web', legacy_dsn['password']))
        inherited_tenant = Tenant.load(store, source)

    def health():
        with closing(onboarding()):
            pass

    return application(origin, secret, FileSystemCache(str(session_dir), mode=0o600), identity,
                       inherited_owner, inherited_tenant, provisioner,
                       auth_routes=lambda app: register_auth_routes(
                           app, identity.connection, origin, default_email=True),
                       tenant_health=health)
