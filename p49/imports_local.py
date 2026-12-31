"""Offline, single-observation review. The caller owns the SQLite transaction."""
from datetime import date, datetime, timezone
from decimal import Decimal
import secrets

from flask import flash, session

import observations
import reporting


CODES = ('SGD', 'USD', 'MYR', 'HKD')
DRAFT = 'market_draft'


def _stage(form, data):
    provider = form.get('provider')
    day = form.get('date', '')
    payload = observations.decode(form.get('payload', ''))
    currency = form.get('currency')
    holding = None
    expected = None
    if provider == 'Alpha Vantage':
        holding = form.get('holding')
        asset = data['holdings'].get(holding)
        if not asset or day < asset['date']:
            raise ValueError('Select an asset open on the requested date.')
        instrument = asset['symbol']
        expected = asset['currency']
    else:
        instrument = form.get('base')
        if 'SGD' not in (instrument, currency):
            raise ValueError('Choose a pair with SGD for portfolio valuation.')
    item = observations.candidate(provider, payload, day, instrument, currency,
                                  expected_currency=expected)
    item.update(value=format(item['value'], 'f'), holding=holding, review_id=secrets.token_hex(12))
    return item


def _conflict(db, item):
    """Identical verified rows are no-ops. Never replace a draft or reverse pair."""
    day, holding, symbol, code = (item[k] for k in ('date', 'holding', 'instrument', 'currency'))
    if holding:
        row = db.execute('select price,currency from prices where date=? and holding=?',
                         (day, holding)).fetchone()
        if row and row[1] == code and Decimal(row[0]) == Decimal(item['value']):
            return True
    else:
        row = db.execute('''select rate,base,status from fx_rates where date=?
                            and ((base=? and quote=?) or (base=? and quote=?))''',
                         (day, symbol, code, code, symbol)).fetchone()
        if row and row[1:] == (symbol, 'Verified') and Decimal(row[0]) == Decimal(item['value']):
            return True
    if row:
        raise ValueError('Conflicting record already exists. Review the saved price or FX rate first.')
    return False


def _confirm(db, data, item, *, fictional=True):
    if item['holding']:
        asset = data['holdings'].get(item['holding'])
        if not asset or (asset['symbol'], asset['currency']) != (item['instrument'], item['currency']):
            raise ValueError('Asset changed since review. Check the listing and import again.')
    if _conflict(db, item):
        return False
    stamp = datetime.now(timezone.utc).isoformat(timespec='seconds')
    method = 'raw daily close' if item['holding'] else 'reference rate'
    provenance = 'Fictional' if fictional else 'Owner-supplied'
    source = f"{provenance} {item['source']} {method} | reviewed {stamp}"
    fields = dict(source=source, date=item['date'])
    if item['holding']:
        page = 'prices'
        fields.update(holding=item['holding'], price=item['value'])
    else:
        page = 'fx-rates'
        fields.update(base=item['instrument'], quote=item['currency'],
                      rate=item['value'], status='Verified')
    reporting.save(db, page, 'new', fields, data, CODES)
    return True


def _coverage(db, data):
    """Read-only freshness indicators. Never backfill a valuation from a stale mark."""
    today = str(date.today())
    prices = {(key, code): day for key, code, day in db.execute(
        'select holding,currency,max(date) from prices where date<=? group by holding,currency',
        (today,))}
    rates = {}
    for day, code in reporting.rates(db):
        if day <= today:
            rates[code] = max(day, rates.get(code, ''))
    needed = {a['currency'] for a in data['accounts'].values() if a['current_cash_balance']}
    for key, asset in data['holdings'].items():
        if asset['units']:
            needed.add(asset['currency'])
            yield f"{asset['symbol']} #{key} ({asset['currency']})", prices.get((key, asset['currency']))
    for code in sorted(needed - {'SGD'}):
        yield f'{code} to SGD', rates.get(code)


def handle(db, data, request, *, fictional=True):
    notice = None
    consume_draft = False
    if request.method == 'POST':
        form = request.form
        action = form.get('action')
        if action == 'review':
            session.pop(DRAFT, None)
            item = _stage(form, data)
            if _conflict(db, item):
                flash('Already recorded. Existing source preserved.')
            else:
                session[DRAFT] = item
        elif action in ('confirm', 'cancel'):
            item = session.get(DRAFT)
            if not item or form.get('review_id') != item['review_id']:
                raise ValueError('Review expired or changed. Check the current draft.')
            if action == 'confirm':
                if form.get('verified') != 'yes':
                    raise ValueError('Confirm the details before saving.')
                saved = _confirm(db, data, item, fictional=fictional)
                notice = 'Verified observation saved.' if saved else 'Already recorded. Existing source preserved.'
            consume_draft = True
        else:
            raise ValueError('Choose a valid import action.')
    return dict(notice=notice, consume_draft=consume_draft, draft=session.get(DRAFT), holdings=data['holdings'], codes=CODES,
                coverage=list(_coverage(db, data)))
