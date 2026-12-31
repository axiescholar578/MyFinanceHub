"""Multi-user application. Routes operate on the verified request tenant."""
from dataclasses import dataclass
from datetime import date
from functools import lru_cache

from flask import abort, g, render_template_string, request

from p51.web import build_app
from p53.application import FIELDS, LABELS, SOURCE
from p53.legacy import legacy_views
from p53.management import register
from p53.market import Market, inventory


@dataclass(frozen=True)
class Tenant:
    store: object
    market: Market
    legacy: dict
    cutover: str
    source_count: int = 0

    @classmethod
    def load(cls, store, source=None):
        with store.open() as db:
            record = db.execute("SELECT target FROM create_submissions WHERE page='p53-source-cutover'").fetchone()
        market = Market(store, inventory(source) if source else {})
        return cls(store, market, legacy_views(source) if source else {},
                   record[0].lstrip('/') if record else date.today().isoformat(),
                   sum(map(len, source.values())) if source else 0)

    def defaults(self):
        today = date.today().isoformat()
        expense_month = max((row['date'][:7] for row in self.legacy.get('expenses', {}).values()),
                            default=today[:7])
        return {'open': self.cutover, 'close': today, 'month': today[:7], 'dashboard_month': '',
                'budget_month': '', 'expense_month': expense_month, 'legacy': self.legacy, 'market': self.market}

    def refresh(self):
        with self.store.open() as db:
            has_holdings = db.execute("SELECT 1 FROM records WHERE kind='holdings' LIMIT 1").fetchone()
        if has_holdings:
            self.market.refresh_if_stale()


def application(origin, secret, cache, identity, inherited_owner, inherited_tenant, provisioner, *,
                auth_routes, tenant_health=None):
    @lru_cache(maxsize=128)
    def open_tenant(owner):
        store = provisioner.store(owner)
        with store.open() as db:
            if db.execute('SELECT auth_owner FROM p55_owner_binding WHERE singleton').fetchone() != (owner,):
                raise ValueError('The personal ledger is bound to a different identity.')
        return Tenant.load(store)

    def tenant_for(owner, *, provision):
        if owner == inherited_owner:
            return inherited_tenant
        if provision:
            provisioner.provision(owner)
        return open_tenant(owner)

    def archive(_owner):
        tenant = g.ledger_tenant
        if not tenant.source_count:
            abort(404)
        table = request.args.get('table')
        rows = []
        if table is not None:
            if table not in LABELS:
                abort(404)
            with tenant.store.open() as db:
                rows = [row for row, in db.execute(
                    'SELECT payload FROM p53_source WHERE relation = ? ORDER BY length(source_id), source_id', (table,))]
        columns = [key for key in FIELDS.get(table, '').split() if rows and key in rows[0]]
        return render_template_string(SOURCE, table=table, labels=LABELS, columns=columns, rows=rows,
                                      total=tenant.source_count, filename=None, gaps=(
            'Cash tracking starts when a verified cash baseline is entered.',
            'Historical returns require independently evidenced valuation and flow coverage.',
        ))

    app = build_app(origin, secret, cache, identity, {}, lambda _owner: g.ledger_tenant.defaults(),
                    profile='Render target', migration_review=archive,
                    local_routes=lambda app, authenticated: register(
                        app, authenticated, hosted=True, tenant_for=lambda: g.ledger_tenant),
                    tenant_for=tenant_for, auth_routes=auth_routes,
                    on_tenant_login=Tenant.refresh, tenant_health=tenant_health)
    app.config['SESSION_COOKIE_NAME'] = '__Host-myfinancehub_p55_multi'

    @app.context_processor
    def working_profile():
        tenant = g.get('ledger_tenant')
        has_archive = bool(tenant and tenant.source_count)
        return {'p53_working': True, 'p53_source_tables': LABELS if has_archive else {},
                'p53_market_enabled': True, 'p53_has_archive': has_archive}

    return app
