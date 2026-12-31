"""Optional account routes for a Supabase Auth deployment with email delivery."""
from secrets import compare_digest, token_urlsafe
from time import time
from urllib.parse import urlsplit
import re

from flask import Blueprint, abort, redirect, render_template_string, request, session, url_for
from flask_session.base import ServerSideSessionInterface
from httpx import HTTPError
from supabase_auth.errors import AuthError
from supabase_auth.helpers import generate_pkce_challenge, generate_pkce_verifier


EMAIL = re.compile(r'[^\s@]+@[^\s@]+\.[^\s@]+')
TOKEN_HASH = re.compile(r'[A-Za-z0-9_-]{20,256}')
PENDING_LINK = 'p55_pending_email_link'
PKCE_FLOW = 'p55_pending_pkce_flow'
CSRF = 'p55_email_form_token'
SEND_AFTER = 'p55_email_send_after'
SEND_NOTICE = 'If the address is eligible, an email will arrive with the next step.'
INVALID_LINK = 'This link is unavailable or has expired. Request a new email.'

FORM = '''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{ title }} · MyFinanceHub</title>
<style>body{margin:0;background:#f1f5f4;color:#17343a;font:1rem system-ui}
main{max-width:26rem;margin:10vh auto;padding:1.4rem}form,label{display:grid;gap:.5rem}
form{gap:1rem}input,button{font:inherit;padding:.75rem;border:1px solid #9aacab;border-radius:.4rem}
button{background:#00695b;color:white}</style></head>
<body><main><h1>{{ title }}</h1>{% if message %}<p role="status">{{ message }}</p>{% endif %}
{% if form %}<form method="post" action="{{ request.path }}">
<input type="hidden" name="form_token" value="{{ token }}">
{% if email %}<label>Email<input name="email" type="email" required maxlength="254" autocomplete="email"></label>{% endif %}
{% if password %}<label>New password<input name="password" type="password" required minlength="8" maxlength="1024" autocomplete="new-password"></label>
<label>Repeat password<input name="repeat_password" type="password" required minlength="8" maxlength="1024" autocomplete="new-password"></label>{% endif %}
<button>{{ action }}</button></form>{% endif %}
<p><a href="/login">Sign in</a></p></main></body></html>'''


def register_auth_routes(app, new_auth, origin, *, default_email=False):
    """Install email workflows explicitly. new_auth creates a fresh client per request.

    Use default provider email links with PKCE or explicit token-hash templates.
    A successful email action never provisions a ledger or establishes app login.
    """
    parsed = urlsplit(origin)
    local = parsed.scheme == 'http' and parsed.hostname == '127.0.0.1'
    if (not parsed.hostname or not (parsed.scheme == 'https' or local) or parsed.username
            or parsed.password or parsed.path or parsed.query or parsed.fragment):
        raise ValueError('Configure an explicit HTTPS origin or a loopback test origin.')
    if not isinstance(app.session_interface, ServerSideSessionInterface):
        raise ValueError('Email verification requires server-side sessions.')

    routes = Blueprint('multi_auth', __name__)

    @routes.before_request
    def guard():
        if request.host != parsed.netloc or (local and request.remote_addr != '127.0.0.1'):
            abort(403)
        if request.method == 'POST':
            if request.headers.get('Origin', origin) != origin or request.headers.get('Sec-Fetch-Site') == 'cross-site':
                abort(403)
            token = session.get(CSRF, '')
            supplied = request.form.get('form_token', '')
            if not token or not compare_digest(token.encode(), supplied.encode()):
                abort(400, 'Reload the form and try again.')

    @routes.after_request
    def private_response(response):
        response.headers['Referrer-Policy'] = 'no-referrer'
        response.headers['Cache-Control'] = 'no-store'
        return response

    def page(title, *, action=None, email=False, password=False, message=None, status=200):
        token = session.setdefault(CSRF, token_urlsafe()) if action else None
        return render_template_string(FORM, title=title, action=action, token=token, form=bool(action),
                                      email=email, password=password, message=message), status

    def passwords_match():
        password = request.form.get('password', '')
        return 8 <= len(password) <= 1024 and password == request.form.get('repeat_password', '')

    def email_form(title, action, send, *, password=False):
        if request.method == 'GET':
            return page(title, email=True, password=password, action=action)
        email = request.form.get('email', '').strip()
        invalid = ('Enter a valid email address.' if len(email) > 254 or not EMAIL.fullmatch(email) else None)
        if not invalid and password and not passwords_match():
            invalid = 'Enter matching passwords of at least eight characters.'
        if invalid:
            return page(title, email=True, password=password, action=action, message=invalid, status=400)
        now = time()
        if now >= session.get(SEND_AFTER, 0):
            session[SEND_AFTER] = now + 60
            try:
                send(new_auth(), email)
            except (AuthError, HTTPError):
                # Use the same response for unknown accounts, throttling and send failures.
                pass
        return page(title, message=SEND_NOTICE)

    def confirmation_redirect():
        return origin + url_for('multi_auth.confirm')

    def send_pkce(client, email, purpose, redirect_to, endpoint, fields):
        verifier = generate_pkce_verifier()
        # The pinned SDK does not attach PKCE to its email signup/recover helpers.
        client._request('POST', endpoint, redirect_to=redirect_to, body={
            **fields, 'email': email, 'code_challenge': generate_pkce_challenge(verifier),
            'code_challenge_method': 's256',
        })
        session[PKCE_FLOW] = [purpose, verifier, email.casefold(), time() + 60 * 60]
        session.pop(PENDING_LINK, None)

    def send_signup(client, email):
        password = request.form['password']
        if default_email:
            return send_pkce(client, email, 'email', confirmation_redirect(), 'signup', {'password': password})
        return client.sign_up({'email': email, 'password': password,
                               'options': {'email_redirect_to': confirmation_redirect()}})

    def send_recovery(client, email):
        redirect_to = origin + url_for('multi_auth.reset')
        if default_email:
            return send_pkce(client, email, 'recovery', redirect_to, 'recover', {})
        return client.reset_password_for_email(email, {'redirect_to': redirect_to})

    @routes.route('/register', methods=['GET', 'POST'])
    def register():
        return email_form('Create an account', 'Create account', send_signup, password=True)

    @routes.route('/auth/resend', methods=['GET', 'POST'])
    def resend():
        if default_email:
            # GoTrue resend does not expose a PKCE challenge. Restart the signup flow.
            return redirect(url_for('multi_auth.register'), 303)
        return email_form('Resend confirmation', 'Send email', lambda client, email: client.resend({
            'type': 'signup', 'email': email, 'options': {'email_redirect_to': confirmation_redirect()},
        }))

    @routes.route('/auth/recovery', methods=['GET', 'POST'])
    def recovery():
        return email_form('Recover your account', 'Send email', send_recovery)

    def email_link(title, action, otp_type, *, password=False):
        if request.method == 'HEAD':
            return '', 204
        parameter = 'code' if default_email else 'token_hash'
        flow = session.get(PKCE_FLOW) if default_email else None
        if request.method == 'GET' and parameter in request.args:
            submitted = request.args.getlist(parameter)
            # A later email link cannot replace an already rendered form's target.
            session.pop(CSRF, None)
            valid_flow = not default_email or (flow and flow[0] == otp_type and flow[3] >= time())
            if valid_flow and len(submitted) == 1 and TOKEN_HASH.fullmatch(submitted[0]):
                session[PENDING_LINK] = [otp_type, submitted[0], time() + 15 * 60]
            else:
                session.pop(PENDING_LINK, None)
            # Remove the credential before rendering any page or following links.
            return redirect(request.path, 303)
        pending = session.get(PENDING_LINK)
        if not pending or pending[0] != otp_type or pending[2] < time():
            return page(title, message=INVALID_LINK, status=400)
        if request.method == 'GET':
            return page(title, action=action, password=password)
        if password and not passwords_match():
            return page(title, action=action, password=True,
                        message='Enter matching passwords of at least eight characters.', status=400)
        session.pop(PENDING_LINK, None)
        if default_email:
            session.pop(PKCE_FLOW, None)
        client = new_auth()
        try:
            if default_email:
                if not flow or flow[0] != otp_type or flow[3] < time():
                    return page(title, message=INVALID_LINK, status=400)
                result = client.exchange_code_for_session({'auth_code': pending[1], 'code_verifier': flow[1]})
                if not result.user or (result.user.email or '').casefold() != flow[2]:
                    return page(title, message=INVALID_LINK, status=400)
            else:
                result = client.verify_otp({'token_hash': pending[1], 'type': otp_type})
            if not result.user or not result.session:
                return page(title, message=INVALID_LINK, status=400)
            if password:
                # The SDK keeps this recovery credential in its request-local session only.
                client.update_user({'password': request.form['password']})
        except (AuthError, HTTPError):
            return page(title, message=INVALID_LINK, status=400)
        finally:
            try:
                client.sign_out({'scope': 'local'})
            except (AuthError, HTTPError):
                pass
        if password:
            session.clear()
        return page(title, message='Password updated. Sign in to continue.' if password else
                    'Email confirmed. Sign in to continue.')

    @routes.route('/auth/confirm', methods=['GET', 'POST'])
    def confirm():
        return email_link('Confirm your email', 'Confirm email', 'email')

    @routes.route('/auth/reset', methods=['GET', 'POST'])
    def reset():
        return email_link('Set a new password', 'Set password', 'recovery', password=True)

    app.register_blueprint(routes)
