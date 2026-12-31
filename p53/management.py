"""Authenticated local market and opening cash setup routes."""
from copy import deepcopy
from datetime import date
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import re
from urllib.parse import urlencode

from flask import abort, flash, jsonify, redirect, render_template, request
from jinja2 import ChoiceLoader, FileSystemLoader

from p51.web import check_form_token


def ledger_records(db, schema):
    result = {table: {} for table in schema}
    for key, table, payload in db.execute('SELECT id,kind,data FROM records ORDER BY id'):
        result[table][str(key)] = json.loads(payload)
    return result


def cash_version(accounts):
    return sha256(json.dumps(accounts, sort_keys=True).encode()).hexdigest()


def update_cash(store, submitted):
    import preview

    with store.open(write=True) as db, db:
        ledger = ledger_records(db, preview.schema)
        accounts = ledger['accounts']
        if submitted.get('version') != cash_version(accounts):
            raise ValueError('The accounts changed. Reload the opening cash page and try again.')
        keys = submitted.getlist('apply')
        if not keys or len(keys) != len(set(keys)) or any(key not in accounts for key in keys):
            raise ValueError('Select valid accounts to update.')
        for key in keys:
            values, dates = submitted.getlist('amount_' + key), submitted.getlist('date_' + key)
            if len(values) != 1 or len(dates) != 1:
                raise ValueError('Each changed account needs one amount and date.')
            amount, day = values[0].strip(), dates[0]
            if amount and not re.fullmatch(r'-?[0-9]{1,10}(?:\.[0-9]{1,2})?', amount):
                raise ValueError('Enter a signed cash amount with up to two decimals, or leave it blank.')
            if date.fromisoformat(day).isoformat() != day or day > date.today().isoformat():
                raise ValueError('Enter a valid opening date through today.')
            if amount and day < accounts[key]['opening_balance_date']:
                raise ValueError('Cash tracking cannot begin before the account exists.')
            accounts[key].update(opening_balance=str(Decimal(amount)) if amount else None,
                                 cash_baseline_date=day if amount else None,
                                 opening_evidence='Owner-entered cash baseline' if amount else None)
        preview.calculate(deepcopy(ledger), validate_prices=True, connection=db)
        for key in keys:
            db.execute("UPDATE records SET data=? WHERE id=? AND kind='accounts'",
                       (json.dumps(accounts[key]), key))
        return len(keys)


def register(app, authenticated, store=None, market=None, owner=None, *, hosted=False, tenant_for=None):
    app.jinja_loader = ChoiceLoader([app.jinja_loader, FileSystemLoader(Path(__file__).parent)])

    def resources(signed_in):
        if tenant_for is not None:
            tenant = tenant_for()
            return tenant.store, tenant.market
        if signed_in != owner:
            abort(403)
        return store, market

    @app.route('/p53/market', methods=['GET', 'POST'])
    @authenticated
    def market_center(_client, signed_in):
        _, market = resources(signed_in)
        if request.method == 'POST':
            check_form_token()
            try:
                if request.form.get('action') == 'refresh':
                    started = market.refresh()
                    flash('Market refresh started.' if started else 'A market refresh is already running.')
                    if request.form.get('return_to') == 'portfolio':
                        filters = {key: request.form.get(key, '') for key in ('as_of', 'currency', 'q')}
                        return redirect('/portfolio-dashboard?' + urlencode(
                            dict((key, value) for key, value in filters.items() if value) | {'refresh': 'pending'}))
                elif request.form.get('action') == 'schedule' and not hosted:
                    market.settings(int(request.form.get('hours', '')))
                    flash('Schedule saved. Scheduled refreshes run while the local application is open.')
                else:
                    abort(400)
            except ValueError as error:
                flash(str(error))
            return redirect('/p53/market')
        settings, snapshot = market.state()
        return render_template('management.html', kind='market', settings=settings, snapshot=snapshot,
                               instruments=market.instruments, running=market.lock.locked(), decimal=Decimal, hosted=hosted)

    @app.get('/p53/market/status')
    @authenticated
    def market_status(_client, signed_in):
        _, market = resources(signed_in)
        settings, _ = market.state()
        return jsonify(running=market.lock.locked(), error=settings.get('error'))

    @app.route('/p53/opening-cash', methods=['GET', 'POST'])
    @authenticated
    def opening_cash(_client, signed_in):
        store, _ = resources(signed_in)
        if request.method == 'POST':
            check_form_token()
            try:
                count = update_cash(store, request.form)
                flash(f'Saved opening cash settings for {count} accounts.')
            except ValueError as error:
                flash(str(error))
            return redirect('/p53/opening-cash')
        import preview
        with store.open() as db:
            accounts = ledger_records(db, preview.schema)['accounts']
        return render_template('management.html', kind='cash', accounts=accounts, version=cash_version(accounts), today=date.today().isoformat())
