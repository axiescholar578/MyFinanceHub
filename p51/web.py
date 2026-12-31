"""Fixture-free Flask entry point for the P50 PostgreSQL workflows."""
from datetime import date, timedelta
from functools import wraps
import json
import os
from pathlib import Path
from secrets import compare_digest, token_urlsafe
import sys
from urllib.parse import urlsplit
from uuid import UUID

from cachelib.file import FileSystemCache
from flask import Flask, abort, g, jsonify, redirect, render_template_string, request, session
from flask_session import Session
from werkzeug.security import check_password_hash


ROOT = Path(__file__).resolve().parents[1]
LOGIN = """<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Sign in · MyFinanceHub</title>
<style>body{margin:0;background:#f1f5f4;color:#17343a;font:1rem system-ui}main{max-width:26rem;margin:10vh auto;padding:1.4rem}form,label{display:grid;gap:.5rem}form{gap:1rem}input,button{font:inherit;padding:.75rem;border:1px solid #9aacab;border-radius:.4rem}button{background:#00695b;color:white}</style>
<main><h1>MyFinanceHub</h1><p>{{ profile }}</p>
{% if error %}<p role="alert">{{ error }}</p>{% endif %}
<form method="post"><input type="hidden" name="local_form_token" value="{{session.local_form_token}}">
<label>Email<input name="email" type="email" required autocomplete="username" maxlength="254"></label>
<label>Password<input name="password" type="password" required autocomplete="current-password" maxlength="1024"></label>
<button>Sign in</button></form>
{% if self_service %}<p><a href="/register">Create an account</a> · <a href="/auth/recovery">Reset password</a></p>{% endif %}
</main></html>"""


class SupabaseIdentity:
    def __init__(self, url, key):
        self.url = url
        self.key = key

    def connection(self):
        from supabase import create_client
        from supabase.client import ClientOptions

        return create_client(self.url, self.key, options=ClientOptions(
            persist_session=False, auto_refresh_token=False,
        )).auth

    def sign_in(self, email, password):
        return self.connection().sign_in_with_password({'email': email, 'password': password})

    def verify(self, token):
        return self.connection().get_user(token).user

    def refresh(self, token):
        return self.connection().refresh_session(token)


class LocalIdentity:
    def __init__(self, owner, email, password_hash):
        from types import SimpleNamespace

        self.user = SimpleNamespace(id=owner, email=email)
        self.password_hash = password_hash
        self.token = token_urlsafe()

    def sign_in(self, email, password):
        from types import SimpleNamespace

        valid_password = check_password_hash(self.password_hash, password)
        if valid_password and email.casefold() == self.user.email.casefold():
            return SimpleNamespace(user=self.user, session=SimpleNamespace(
                access_token=self.token, refresh_token=None))
        return None

    def verify(self, token):
        return self.user if compare_digest(token, self.token) else None


def check_form_token():
    token = session.get('local_form_token')
    supplied = request.form.get('local_form_token', '')
    if not token or not compare_digest(token.encode(), supplied.encode()):
        abort(400, 'Reload the form and try again.')


def build_app(origin, secret_key, session_cache, identity, owner_connections, defaults, *,
              profile, migration_review=None, read_only=False, fictional=False, local_routes=None, on_login=None,
              tenant_for=None, auth_routes=None, on_tenant_login=None, tenant_health=None):
    from supabase_auth.errors import AuthApiError

    sys.path[:0] = [str(ROOT / 'p49'), str(ROOT / 'p49' / 'integration')]
    from p51.runtime import register_workflows

    parsed = urlsplit(origin)
    local = profile != 'Render target'
    if read_only and (not local or parsed.scheme != 'http' or parsed.hostname != '127.0.0.1'):
        raise ValueError('The read-only preview requires an HTTP loopback origin.')
    fictional = fictional or profile == 'Fictional PostgreSQL test'
    app = Flask(__name__, static_folder=None, template_folder=str(ROOT / 'p49'))
    from jinja2 import ChoiceLoader, FileSystemLoader

    app.jinja_loader = ChoiceLoader([app.jinja_loader, FileSystemLoader(ROOT / 'p49' / 'integration')])
    app.config.update(
        SECRET_KEY=secret_key, TRUSTED_HOSTS=[parsed.hostname],
        MAX_CONTENT_LENGTH=1_000_000, SESSION_TYPE='cachelib', SESSION_CACHELIB=session_cache,
        SESSION_COOKIE_NAME=('myfinancehub_p52_preview' if read_only else
                             'myfinancehub_p51_local' if local else '__Host-myfinancehub_p51'),
        SESSION_COOKIE_SECURE=not local, SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE='Lax',
        SESSION_PERMANENT=True, PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
    )
    Session(app)
    routes = {}

    def authenticated(view):
        @wraps(view)
        def wrapper(*args, **kwargs):
            owner = session.get('user_id')
            token = session.get('access_token')
            if not owner or not token or (tenant_for is None and owner not in owner_connections):
                return redirect('/login')
            try:
                try:
                    user = identity.verify(token)
                except AuthApiError as error:
                    refresh = session.get('refresh_token')
                    if not refresh or 'expired' not in str(error).lower():
                        raise
                    renewed = identity.refresh(refresh)
                    if not renewed.session or not renewed.session.refresh_token:
                        raise AuthApiError('Session could not be renewed', 401, 'session_not_found')
                    user = identity.verify(renewed.session.access_token)
                    if user and str(user.id) == owner:
                        session['access_token'] = renewed.session.access_token
                        session['refresh_token'] = renewed.session.refresh_token
            except AuthApiError as error:
                if error.status and error.status >= 500:
                    return 'Authentication temporarily unavailable.', 503
                session.clear()
                return redirect('/login')
            except Exception:
                return 'Authentication temporarily unavailable.', 503
            if user is None or str(user.id) != owner:
                session.clear()
                return redirect('/login')
            if tenant_for is not None:
                if not user.email_confirmed_at:
                    session.clear()
                    return redirect('/login')
                try:
                    g.ledger_tenant = tenant_for(owner, provision=False)
                except Exception as error:
                    app.logger.warning('Tenant lookup failed (%s)', type(error).__name__)
                    return 'Ledger temporarily unavailable.', 503
                if g.ledger_tenant is None:
                    session.clear()
                    return redirect('/login')
            return view(None, owner, *args, **kwargs)

        return wrapper

    register_workflows(app, routes, owner_connections, defaults=defaults if callable(defaults) else lambda _owner: defaults,
                       authenticate=authenticated, migration_readiness=migration_review is not None,
                       store_for=(lambda _owner: g.ledger_tenant.store) if tenant_for else None)

    @app.context_processor
    def profile_labels():
        return dict(p51_profile=profile, p51_fictional=fictional, p52_read_only=read_only,
                    p51_data_label='Fictional data' if fictional else 'Private records')

    @app.before_request
    def guard():
        if request.path == '/healthz' and request.method in ('GET', 'HEAD'):
            return None
        if request.host != parsed.netloc or (local and request.remote_addr != '127.0.0.1'):
            abort(403)
        email_link = auth_routes is not None and request.method in ('GET', 'HEAD') and request.path in (
            '/auth/confirm', '/auth/reset')
        if request.headers.get('Origin', origin) != origin or (
                request.headers.get('Sec-Fetch-Site') == 'cross-site' and not email_link):
            abort(403)
        g.p49_nonce = token_urlsafe()
        g.p51_fictional = fictional
        matched = routes.get(request.path)
        if matched is not None:
            if read_only and (request.method not in ('GET', 'HEAD') or 'edit' in request.args):
                abort(403, 'Financial records are read-only in this local preview.')
            return matched()

    @app.after_request
    def headers(response):
        response.headers['Cache-Control'] = 'no-store'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers.setdefault('Referrer-Policy', 'same-origin')
        response.headers['Content-Security-Policy'] = (
            "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
            "base-uri 'none'; frame-ancestors 'none'"
        )
        if getattr(g, 'p49_nonce', None):
            response.headers['Content-Security-Policy'] += f"; script-src 'nonce-{g.p49_nonce}'"
            if request.path == '/portfolio-dashboard' and request.args.get('refresh') == 'pending' and local_routes is not None:
                response.headers['Content-Security-Policy'] += "; connect-src 'self'"
        return response

    @app.get('/healthz')
    def health():
        try:
            if tenant_health is not None:
                tenant_health()
            for store in owner_connections.values():
                with store.open() as database:
                    database.execute('select 1 from records limit 1').fetchone()
        except Exception:
            return jsonify(status='unavailable'), 503
        return jsonify(status='ready')

    @app.route('/login', methods=['GET', 'POST'])
    def login():
        error = None
        if request.method == 'POST':
            check_form_token()
            email, password = request.form.get('email', '').strip(), request.form.get('password', '')
            result = None
            if len(email) <= 254 and len(password) <= 1024 and email and password:
                try:
                    result = identity.sign_in(email, password)
                except AuthApiError as auth_error:
                    if auth_error.status and auth_error.status >= 500:
                        return 'Authentication temporarily unavailable.', 503
                except Exception:
                    return 'Authentication temporarily unavailable.', 503
            accepted = result and result.session and result.user
            if accepted and tenant_for is not None:
                try:
                    verified = identity.verify(result.session.access_token)
                    accepted = bool(verified and verified.email_confirmed_at and
                                    str(verified.id) == str(result.user.id))
                    if accepted:
                        g.ledger_tenant = tenant_for(str(verified.id), provision=True)
                        accepted = g.ledger_tenant is not None
                except Exception as error:
                    app.logger.warning('Tenant sign-in setup failed (%s)', type(error).__name__)
                    return 'Ledger temporarily unavailable.', 503
            elif accepted:
                accepted = str(result.user.id) in owner_connections
            if accepted:
                session.clear()
                session.update(user_id=str(result.user.id), email=result.user.email,
                               access_token=result.session.access_token, refresh_token=result.session.refresh_token)
                app.session_interface.regenerate(session)
                if on_login is not None or on_tenant_login is not None:
                    try:
                        if on_tenant_login is not None:
                            on_tenant_login(g.ledger_tenant)
                        else:
                            on_login()
                    except Exception as error:
                        app.logger.warning('Post-login refresh check failed (%s)', type(error).__name__)
                return redirect('/')
            error = 'Check your email and password.'
        session.setdefault('local_form_token', token_urlsafe())
        return render_template_string(LOGIN, profile=profile, error=error,
                                      self_service=auth_routes is not None), 401 if error else 200

    @app.post('/p49/logout')
    def p49_logout():
        check_form_token()
        session.clear()
        return redirect('/login')

    if migration_review is not None:
        @app.get('/p49/migration-readiness')
        @authenticated
        def p49_migration_readiness(_client, owner):
            session.setdefault('local_form_token', token_urlsafe())
            return migration_review(owner)

    if local_routes is not None:
        if read_only:
            raise ValueError('Management routes require a writable profile.')
        local_routes(app, authenticated)
    if auth_routes is not None:
        auth_routes(app)
    return app


def from_environment():
    """Start only with an explicitly provisioned PostgreSQL owner and auth profile."""
    from functools import partial
    from psycopg2 import connect
    from psycopg2.extensions import parse_dsn
    from p51.migration import RECEIPT_PAGE
    from p51.runtime import OwnerStore

    mode = os.environ.get('P51_PROFILE')
    if mode not in ('local-export', 'render'):
        raise RuntimeError('Set P51_PROFILE to local-export or render.')
    local = mode == 'local-export'
    origin = os.environ['P51_ORIGIN'].rstrip('/')
    public = urlsplit(origin)
    expected_scheme = 'http' if local else 'https'
    if (public.scheme != expected_scheme or not public.hostname or public.path or public.query
            or public.fragment or public.username or (local and public.hostname != '127.0.0.1')):
        raise RuntimeError('P51_ORIGIN must be an explicit origin for the selected profile.')
    owner = str(UUID(os.environ['P51_OWNER_ID']))
    dsn = parse_dsn(os.environ['P51_DATABASE_DSN'])
    if set(dsn) - {'host', 'port', 'dbname', 'user', 'password', 'sslmode', 'sslrootcert'}:
        raise RuntimeError('P51_DATABASE_DSN contains unsupported connection options.')
    if not all(dsn.get(key) for key in ('host', 'port', 'dbname', 'user', 'password')):
        raise RuntimeError('Use explicit database connection settings for the dedicated owner role.')
    if local and dsn['host'] != '127.0.0.1':
        raise RuntimeError('The local export profile requires loopback PostgreSQL.')
    if not local and (dsn.get('sslmode') != 'verify-full' or not dsn.get('sslrootcert')):
        raise RuntimeError('The Render target requires verify-full PostgreSQL TLS and a CA file.')
    if local and os.environ.get('P51_LOCAL_PASSWORD_HASH'):
        identity = LocalIdentity(owner, os.environ['P51_LOCAL_EMAIL'], os.environ['P51_LOCAL_PASSWORD_HASH'])
    else:
        auth_url = os.environ['P51_SUPABASE_URL'].rstrip('/')
        auth = urlsplit(auth_url)
        if (auth.scheme != expected_scheme or not auth.hostname or auth.path or auth.query or auth.fragment
                or auth.username or (local and auth.hostname != '127.0.0.1')):
            raise RuntimeError('The Auth URL must be an explicit origin for the selected profile.')
        identity = SupabaseIdentity(auth_url, os.environ['P51_SUPABASE_PUBLIC_KEY'])
    secret = os.environ['P51_SECRET_KEY']
    if len(secret) < 32:
        raise RuntimeError('P51_SECRET_KEY must be a random secret of at least 32 characters.')
    session_dir = Path(os.environ['P51_SESSION_DIR']).resolve()
    if session_dir.is_relative_to(ROOT):
        raise RuntimeError('P51_SESSION_DIR must be outside the application source directory.')
    session_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    opening, closing = (date.fromisoformat(os.environ[key]) for key in ('P51_OPEN', 'P51_CLOSE'))
    if not opening < closing <= date.today():
        raise RuntimeError('Set the reviewed coverage interval using P51_OPEN and P51_CLOSE.')
    store = OwnerStore(os.environ['P51_LEDGER_SCHEMA'], dsn['user'], partial(connect, connect_timeout=5, **dsn))
    with store.open() as ledger:
        receipts = ledger.execute('select target from create_submissions where page=?', (RECEIPT_PAGE,)).fetchall()
    if len(receipts) != 1 or json.loads(receipts[0][0]).get('owner') != owner:
        raise RuntimeError('The reviewed ledger owner does not match the application configuration.')
    return build_app(origin, secret, FileSystemCache(str(session_dir), mode=0o600), identity, {owner: store},
                     defaults={'open': opening.isoformat(), 'close': closing.isoformat()},
                     profile='Local reviewed export' if local else 'Render target')
