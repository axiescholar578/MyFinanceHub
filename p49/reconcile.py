"""Independent read-only audit of dated preview snapshots against raw entries."""
from collections import defaultdict
from decimal import Decimal as D, ROUND_HALF_UP
from reporting import cash_start


def total(*values):
    return None if None in values else sum(values, D(0))


def audit(db, raw, calculated, day):
    issues, warnings, missing = [], [], set()
    balances, positions = [], []
    accounts = raw['accounts']
    opening = {key: D(a['opening_balance']) if a['opening_balance'] is not None and cash_start(a) <= day else D(0)
               for key, a in accounts.items()}
    movements = {key: defaultdict(D) for key in accounts}
    trade_payments = {
        'BUY': 'trading', 'SELL': 'trading', 'DEPOSIT': 'funding', 'WITHDRAWAL': 'funding',
        'DIVIDEND': 'dividends', 'INTEREST': 'interest',
    }
    trading_fees = defaultdict(D)
    conversion_fees = defaultdict(D)
    rates = {}
    for when, base, quote, rate in db.execute(
            "select date,base,quote,rate from fx_rates where status='Verified' and date<=?", (day,)):
        if quote == 'SGD':
            rates[when, base] = D(rate)
        elif base == 'SGD':
            rates[when, quote] = D(1) / D(rate)

    def sgd(value, code, when):
        if value is None or not value or code == 'SGD':
            return value
        if (when, code) not in rates:
            missing.add(f'{when} needs a verified {code} to SGD rate.')
            return None
        return value * rates[when, code]

    def compare(label, expected, actual, exact=False):
        if expected == actual:
            return
        # Allow sub-cent artifacts from different weighted-average division orders.
        if not exact and None not in (expected, actual) and abs(expected-actual) < D('0.005'):
            return
        issues.append(f'{label} expected {expected if expected is not None else "Unavailable"}, '
                      f'ledger shows {actual if actual is not None else "Unavailable"}.')

    def move(account, category, amount, when):
        if cash_start(accounts[account]) <= when:
            movements[account][category] += amount

    def through(kind):
        return ((k, r) for k, r in raw[kind].items() if r['date'] <= day)

    for kind, sign in [('income', 1), ('expenses', -1)]:
        for _, row in through(kind):
            move(row['account'], kind, sign * D(row['amount']), row['date'])
    for key, row in through('transfers'):
        src, dst = row['from_account'], row['to_account']
        if src == dst or accounts[src]['currency'] != accounts[dst]['currency']:
            issues.append(f'Transfer #{key} needs distinct accounts in one currency.')
        move(src, 'transfers', -D(row['amount']), row['date'])
        move(dst, 'transfers', D(row['amount']), row['date'])
    for key, src, dst, amount, rate, fee, receipt, when in db.execute(
            'select id,from_account,to_account,amount,rate,fee,received,date from conversions where date<=?', (day,)):
        received = (D(amount)*D(rate)).quantize(D('0.01'), rounding=ROUND_HALF_UP)
        compare(f'Conversion #{key} receipt', received, D(receipt), exact=True)
        move(src, 'conversions', -D(amount) - D(fee), when)
        move(dst, 'conversions', received, when)
        if cash_start(accounts[src]) <= when:
            conversion_fees[src] += D(fee)

    prices = {key: (D(price), code) for key, price, code in db.execute(
        'select holding,price,currency from prices where date=?', (day,))}
    trades = defaultdict(list)
    for key, row in sorted(through('transactions'), key=lambda item: (item[1]['date'], int(item[0]))):
        trades[row['holding']].append((key, row))
    for key, h in through('holdings'):
        account = h['account']
        code = accounts[account]['currency']
        label = f'{h["symbol"]} #{key}'
        if h['date'] < accounts[account]['opening_balance_date']:
            issues.append(f'{label} precedes its account opening.')
        units = D(h['opening_units'])
        basis = units * D(h['unit_cost']) + D(h['opening_fees'])
        base = sgd(basis, code, h['date'])
        realized = base_realized = income = D(0)
        for tid, row in trades[key]:
            close = row['date']
            action = row['action']
            size, price, fees = (D(row[k]) for k in ('units', 'price', 'fees'))
            posting = D(row['cash'])
            if action == 'BUY':
                posting = -(size * price + fees)
                basis -= posting
                base = total(base, sgd(-posting, code, close))
                units += size
            elif action == 'SELL':
                posting = size * price - fees
                # Rebuild remaining cost from per-unit cost, then infer realized gain.
                remaining = (units-size) * (basis/units)
                gain = posting + remaining - basis
                realized += gain
                compare(f'Sale #{tid} realized', gain, calculated['transactions'][tid]['realized'])
                proceeds = sgd(posting, code, close)
                remaining_base = None if base is None else (units-size) * (base/units)
                gain_sgd = None if base is None or proceeds is None else proceeds + remaining_base - base
                compare(f'Sale #{tid} realized SGD', gain_sgd, calculated['transactions'][tid]['sgd_realized'])
                base_realized = total(base_realized, gain_sgd)
                base = remaining_base if size < units else D(0)
                basis = remaining
                units -= size
            elif action == 'WITHDRAWAL':
                posting = -posting
            elif action in ('DIVIDEND', 'INTEREST'):
                income = total(income, sgd(posting, code, close))
            compare(f'Entry #{tid} cash', posting, calculated['transactions'][tid]['net_cash'])
            move(account, trade_payments[action], posting, close)
            if action in ('BUY', 'SELL') and cash_start(accounts[account]) <= close:
                trading_fees[account] += fees
        entry = calculated['holdings'][key]
        compare(label + ' units', units, entry['units'], exact=True)
        compare(label + ' basis', basis, entry['basis'])
        compare(label + ' SGD basis', base, entry['sgd_basis'])
        compare(label + ' realized SGD', base_realized, entry['sgd_realized'])
        compare(label + ' income SGD', income, entry['sgd_income'])
        value = D(0)
        if units:
            if key not in prices or prices[key][1] != code:
                missing.add(f'{day} needs a {code} price for {label}.')
                value = None
            else:
                value = units * prices[key][0]
        market = sgd(value, code, day)
        unrealized = None if value is None else value - basis
        unrealized_sgd = None if base is None or market is None else market - base
        if value is not None:
            compare(label + ' value', value, entry['value'])
            compare(label + ' unrealized', unrealized, entry['unrealized'])
            compare(label + ' value SGD', market, entry['sgd_value'])
            compare(label + ' unrealized SGD', unrealized_sgd, entry['sgd_unrealized'])
            compare(label + ' total gain SGD', total(base_realized, unrealized_sgd, income), entry['sgd_gain'])
        positions.append(dict(name=label, currency=code, units=units, basis=basis, realized=realized,
                              unrealized=unrealized, market=market, realized_sgd=base_realized,
                              unrealized_sgd=unrealized_sgd))
    for key, account in accounts.items():
        activity = movements[key]
        value = opening[key] + sum(activity.values(), D(0))
        label = f'{account["name"]} #{key}'
        code = account['currency']
        actual = calculated['accounts'][key]['current_cash_balance']
        if actual is None:
            missing.add(label + ' opening cash')
            balances.append(dict(name=label, currency=code, opening=None, expected=None, actual=None, market=None,
                                 trading_fees=trading_fees[key], conversion_fees=conversion_fees[key],
                                 **{kind: activity[kind] for kind in ('income', 'expenses',
                                    'transfers', 'conversions', 'trading', 'funding', 'dividends', 'interest')}))
            continue
        compare(label + ' cash', value, actual)
        if value < 0:
            warnings.append(f'{label} has negative cash. Check funding and borrowing terms.')
        if account['opening_balance_date'] <= day:
            balances.append(dict(name=label, currency=code, opening=opening[key],
                                 expected=value, actual=actual, market=sgd(value, code, day),
                                 trading_fees=trading_fees[key], conversion_fees=conversion_fees[key],
                                 **{kind: activity[kind] for kind in ('income', 'expenses',
                                    'transfers', 'conversions', 'trading', 'funding', 'dividends', 'interest')}))
    cash_total = total(*(item['market'] for item in balances))
    assets = total(*(item['market'] for item in positions))
    return dict(issues=issues, warnings=warnings, missing=sorted(missing), accounts=balances,
                positions=positions, cash=cash_total, assets=assets, net_worth=total(cash_total, assets))
