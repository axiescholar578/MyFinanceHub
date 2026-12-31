"""Read-only view models for the local P50 investment workflows."""
from calendar import monthrange
from datetime import date
from decimal import Decimal as D
import re

import reporting as report


STALE_AFTER_DAYS = 7
TOTALS = ('Purchases', 'Sale proceeds', 'Dividends and interest', 'Fees', 'Net cash flow')


def date_filter(raw, label, errors):
    if not raw:
        return ''
    try:
        if date.fromisoformat(raw).isoformat() == raw:
            return raw
    except ValueError:
        pass
    errors.append(f'Enter a valid {label}.')
    return ''


def transaction_view(args, data, brokers, actions, currency, legacy=()):
    errors = []
    first = date_filter(args.get('start', ''), 'start date', errors)
    last = date_filter(args.get('end', ''), 'end date', errors)
    period = args.get('month', '')
    if 'start' not in args and 'end' not in args and re.fullmatch(r'[0-9]{4}-[0-9]{2}', period):
        first = date_filter(period + '-01', 'month', errors)
        if first:
            month = date.fromisoformat(first)
            last = month.replace(day=monthrange(month.year, month.month)[1]).isoformat()
    if first and last and first > last:
        errors.append('Start date must be on or before end date.')
    account = args.get('account', '')
    action = args.get('type', '')
    query = args.get('q', '').strip()[:120]
    if account and account not in brokers:
        errors.append('Choose an available investment account.')
    if action and action not in actions:
        errors.append('Choose an available transaction type.')

    rows = []
    totals = {}
    if not errors:
        for key, row in sorted(data['transactions'].items(),
                               key=lambda pair: (pair[1]['date'], int(pair[0])), reverse=True):
            symbol = data['holdings'][row['holding']]['symbol']
            code = row['currency']
            if ((currency != 'All' and currency != code) or (account and account != row['account'])
                    or (action and action != row['action']) or query.casefold() not in symbol.casefold()
                    or (first and row['date'] < first) or (last and row['date'] > last)):
                continue
            rows.append(dict(row, id=key, asset=symbol, account_name=data['accounts'][row['account']]['name']))
            bucket = totals.setdefault(code, dict.fromkeys(TOTALS, D(0)))
            if row['action'] == 'BUY':
                bucket['Purchases'] += row['gross']
            elif row['action'] == 'SELL':
                bucket['Sale proceeds'] += row['gross']
            bucket['Dividends and interest'] += row['distribution']
            bucket['Fees'] += D(row['fees'])
            bucket['Net cash flow'] += row['net_cash']
    if not errors:
        account_ids = {row.get('source_id'): key for key, row in data['accounts'].items()}
        for item in legacy:
            code, symbol, day = item['currency'], item['asset'], item['date']
            if ((currency != 'All' and currency != code) or (account and account != account_ids.get(item['account_source_id']))
                    or (action and action != item['action']) or query.casefold() not in symbol.casefold()
                    or (first and day < first) or (last and day > last)):
                continue
            rows.append(item)
            if code is None:
                continue
            bucket = totals.setdefault(code, dict.fromkeys(TOTALS, D(0)))
            if item['action'] == 'BUY':
                bucket['Purchases'] = report.combined(bucket['Purchases'], item['gross'])
            if item['action'] == 'SELL':
                bucket['Sale proceeds'] = report.combined(bucket['Sale proceeds'], item['gross'])
            for label, key in (('Dividends and interest', 'distribution'), ('Fees', 'fees'), ('Net cash flow', 'net_cash')):
                bucket[label] = report.combined(bucket[label], item[key])
    rows.sort(key=lambda row: (row['date'], int(row['id'])), reverse=True)
    return dict(rows=rows, account=account, action=action, query=query, first=first, last=last,
                totals=dict(sorted(totals.items())), errors=errors)


def evidence_status(observation, today):
    if observation is None:
        return 'Missing'
    age = (date.fromisoformat(today) - date.fromisoformat(observation['date'])).days
    if age > STALE_AFTER_DAYS:
        return 'Stale'
    if age:
        return 'Earlier date'
    return 'Current'


def holding_view(db, positions, accounts, today, manual_prices):
    prices = {}
    for row in report.rows(db, 'prices').values():
        position = positions.get(row['holding'])
        if position and row['date'] <= today and row['currency'] == position['currency']:
            prices.setdefault(row['holding'], row)
    verified_rates, today_rates = {}, {}
    for row in report.rows(db, 'fx-rates').values():
        if row['date'] <= today and 'SGD' in (row['base'], row['quote']):
            code = row['base'] if row['quote'] == 'SGD' else row['quote']
            if row['date'] == today:
                today_rates.setdefault(code, row)
            if row['status'] == 'Verified':
                verified_rates.setdefault(code, row)

    rows = []
    for key, position in positions.items():
        code = position['currency']
        account = accounts[position['account']]
        basis, gain = position['basis'], position['unrealized']
        quote = prices.get(key)
        rate = verified_rates.get(code)
        current_rate = today_rates.get(code)
        price_action = f"/prices?edit={quote['id']}" if quote and quote['date'] == today else f'/prices?edit=new&holding={key}'
        fx_action = f"/fx-rates?edit={current_rate['id']}" if current_rate else f'/fx-rates?edit=new&base={code}&quote=SGD'
        rows.append(dict(
            position, id=key, account_name=account['name'], platform=account['platform'],
            unrealized_pct=gain*100/basis if gain is not None and basis > 0 else None,
            quote=quote, latest_fx=rate, manual_price=manual_prices.get(key),
            price_status=evidence_status(quote, today), fx_status=evidence_status(rate, today),
            price_action=price_action, fx_action=fx_action, draft_fx_today=bool(current_rate and current_rate['status'] == 'Draft'),
        ))
    return dict(rows=rows, stale_after_days=STALE_AFTER_DAYS)
