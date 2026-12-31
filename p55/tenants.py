"""Private tenant onboarding and runtime role resolution for an isolated candidate."""
from contextlib import closing
from functools import partial
from hashlib import sha256
import hmac
from pathlib import Path
import re
from uuid import UUID

from psycopg2 import sql
from psycopg2.extensions import encrypt_password

from p51.runtime import OwnerStore


class TenantProvisioner:
    """The web process uses a restricted onboarding login and separate tenant logins."""

    def __init__(self, connect_onboarding, connect_role, credential_secret):
        if not isinstance(credential_secret, bytes) or len(credential_secret) < 32:
            raise ValueError('Use a stable private tenant credential key of at least 32 bytes.')
        self.connect_onboarding = connect_onboarding
        self.connect_role = connect_role
        self.credential_secret = credential_secret

    def _identity(self, owner_id):
        owner = UUID(str(owner_id))
        password = hmac.new(self.credential_secret, b'myfinancehub-tenant-v1\x00' + owner.bytes, sha256).hexdigest()
        schema = 'p55_tenant_' + owner.hex
        role = 'p55_member_' + owner.hex
        return owner, password, schema, role

    def store(self, owner_id):
        """Resolve a previously provisioned tenant without an onboarding connection."""
        _, password, schema, role = self._identity(owner_id)
        return OwnerStore(schema, role, partial(self.connect_role, role, password))

    def provision(self, owner_id):
        owner, password, schema, role = self._identity(owner_id)
        with closing(self.connect_onboarding()) as db, db, db.cursor() as cursor:
            verifier = encrypt_password(password, role, db, 'scram-sha-256')
            cursor.execute('select namespace, runtime_role from p55_tenant_admin.provision(%s::uuid,%s)',
                           (str(owner), verifier))
            if cursor.fetchone() != (schema, role):
                raise ValueError('The tenant registry returned an unexpected binding.')
        return self.store(owner)


def install_tenant_provisioning(connect_admin, onboarding_role):
    """Install once as a trusted administrator on an explicitly designated test database."""
    if (not re.fullmatch(r'[a-z][a-z0-9_]{0,62}', onboarding_role)
            or onboarding_role.startswith(('pg_', 'p55_member_'))
            or onboarding_role in {'public', 'postgres', 'supabase_admin', 'p55_web', 'p55_market',
                                   'anon', 'authenticated', 'service_role'}):
        raise ValueError('Use a dedicated onboarding role.')
    directory = Path(__file__).resolve().parent
    runtime_ddl = (directory.parent / 'p51' / 'runtime_v1.sql').read_text(encoding='utf-8')
    overlay_ddl = (directory / 'tenant_overlay.sql').read_text(encoding='utf-8')
    install = (directory / 'tenant_provision.sql').read_text(encoding='utf-8')
    install = sql.SQL(install.replace('@@TENANT_DDL@@', '{tenant_ddl}').replace(
                     '@@ONBOARDING_ROLE@@', '{onboarding_role}')).format(
        tenant_ddl=sql.Literal(runtime_ddl + '\n' + overlay_ddl), onboarding_role=sql.Identifier(onboarding_role))
    with closing(connect_admin()) as db, db, db.cursor() as cursor:
        cursor.execute('''select rolcanlogin and not (rolsuper or rolcreaterole or rolcreatedb or rolbypassrls
                    or rolreplication or rolinherit) and not exists
                    (select 1 from pg_catalog.pg_auth_members where member = r.oid)
                    from pg_catalog.pg_roles r where rolname=%s''', (onboarding_role,))
        if cursor.fetchone() != (True,):
            raise ValueError('The onboarding login must have no administrative flags or role memberships.')
        cursor.execute(install)
