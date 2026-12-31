"""P53 application workflows with local or hosted authentication."""
from datetime import date
import secrets
from cachelib import SimpleCache
from flask import abort, render_template_string, request
from werkzeug.security import generate_password_hash
from p51.web import LocalIdentity, build_app
from p53.legacy import legacy_views
from p53.management import register

LABELS = {'accounts': 'Accounts', 'holdings': 'Holdings', 'transactions': 'Transactions',
          'income': 'Income', 'expenses': 'Expenses', 'budgets': 'Budgets',
          'assets': 'Assets', 'categories': 'Categories', 'exchange_rates': 'FX rates'}
FIELDS = {
    'accounts': 'id account_name account_type platform base_currency opening_balance current_balance country is_active remarks',
    'holdings': 'id purchase_date account_id asset_id asset_name ticker quantity currency average_cost total_fees cost_basis current_price price_date remarks',
    'transactions': 'id transaction_date transaction_type account_id asset_id quantity price fees cash_amount currency exchange_rate remarks',
    'income': 'id income_date source category amount currency account_id remarks',
    'expenses': 'id transaction_date description category subcategory amount currency account_id remarks',
    'budgets': 'id month category budget_amount currency',
    'assets': 'id ticker asset_name asset_class currency market country isin',
    'categories': 'id category_name type',
    'exchange_rates': 'id rate_date from_currency to_currency exchange_rate remarks',
}

SOURCE = '''
<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Source records | MyFinanceHub</title>
<style>body{font:16px system-ui;background:#f1f5f4;color:#17343a;margin:2rem}nav{display:flex;gap:1rem;flex-wrap:wrap}
article{overflow:auto;background:white}table{border-collapse:collapse;width:100%;font-size:.9rem}
th,td{padding:.65rem;border-bottom:1px solid #cadad7;text-align:left;white-space:nowrap}a{color:#00695b}</style>
<p><a href="/">Working dashboard</a></p><h1>Accepted source records</h1>
<p>Actual data 璺?Read-only archive 璺?{{ total }} records</p>
<nav aria-label="Source record tables">{% for key,label in labels.items() %}
<a href="{{ url_for('p49_migration_readiness', table=key) }}">{{ label }}</a>{% endfor %}</nav>
{% if table %}
<h2>{{ labels[table] }}</h2><p>Source: {{ filename }}</p>
<article tabindex="0"><table><thead><tr>{% for key in columns %}<th scope="col">{{key.replace('_',' ')|capitalize}}</th>{% endfor %}</tr></thead>
<tbody>{% for row in rows %}<tr>{% for key in columns %}<td>{{row[key] or 'Unavailable'}}</td>{% endfor %}</tr>{% endfor %}</tbody></table></article>
{% else %}
<h2>Coverage</h2><p>Source brokerage cash, historical valuations and investment returns are unavailable.</p>
<ul>{% for gap in gaps %}<li>{{ gap }}</li>{% endfor %}</ul>
{% endif %}</html>
'''


def create_application(store, metadata, snapshot, total, email, password, port, source_data=None, market=None, *, owner=None, origin=None,
                       identity=None, secret=None, cache=None):
    def archive(signed_in):
        if signed_in != owner:
            abort(403)
        table = request.args.get('table')
        rows = []
        if table:
            if table not in LABELS:
                abort(404)
            with store.open() as db:
                rows = [row for row, in db.execute(
                    'SELECT payload FROM p53_source WHERE relation = ? ORDER BY length(source_id), source_id', (table,))]
        columns = [key for key in FIELDS.get(table, '').split() if rows and key in rows[0]]
        return render_template_string(SOURCE, table=table, labels=LABELS, columns=columns, rows=rows, total=total,
                                      filename=metadata.get(table, {}).get('filename'), gaps=snapshot['gaps'])

    day = date.today().isoformat()
    legacy = legacy_views(source_data) if source_data else {}
    expense_month = max((row['date'][:7] for row in legacy.get('expenses', {}).values()), default=day[:7])
    with store.open() as db:
        cutover_row = db.execute("SELECT target FROM create_submissions WHERE page='p53-source-cutover'").fetchone()
    cutover = cutover_row[0].lstrip('/') if cutover_row else day

    def defaults(_owner):
        today = date.today().isoformat()
        return {'open': cutover, 'close': today, 'month': today[:7], 'dashboard_month': '',
                'budget_month': '', 'expense_month': expense_month, 'legacy': legacy, 'market': market}

    app = build_app(origin or f'http://127.0.0.1:{port}', secret or secrets.token_urlsafe(32),
                    cache or SimpleCache(), identity or LocalIdentity(owner, email, generate_password_hash(password)),
                    {owner: store},
                    defaults,
                    on_login=market.refresh_if_stale if origin and market else None,
                    local_routes=(lambda app, authenticate: register(app, authenticate, store, market, owner, hosted=origin is not None)) if market else None,
                    profile='Render target' if origin else 'P53 璺?Local working ledger', migration_review=archive)
    if origin is None:
        app.config['SESSION_COOKIE_NAME'] = 'myfinancehub_p53_working'
    @app.context_processor
    def working_profile():
        return {'p53_working': True, 'p53_source_tables': LABELS, 'p53_market_enabled': market is not None}

    return app


