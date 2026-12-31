"""Read-only close-to-close reporting for the complete fictional ledger."""
from collections import defaultdict
from copy import deepcopy
from datetime import date
from decimal import Decimal as D

import reporting
from performance_charts import chart_data, fx_observation_dates, has_cash_observation, sample_totals
from returns import xirr, twr


def performance(db, data, calculate, start, end, *, charts=False):
    rates = reporting.rates(db)
    prices = {(day, key, code): D(value) for day, key, value, code in
              db.execute('select date,holding,price,currency from prices')}
    conversions = reporting.rows(db, 'conversions').values()
    dates = {start, end}
    for kind in ('accounts', 'income', 'expenses', 'transactions', 'holdings'):
        for row in data[kind].values():
            dates.add(row.get('date') or row.get('opening_balance_date'))
    dates.update(c['date'] for c in conversions)
    dates.update(row['cash_baseline_date'] for row in data['accounts'].values() if row.get('cash_baseline_date'))
    if charts:
        dates.update(f'{year}-12-31' for year in range(int(start[:4]), int(end[:4])))
    cash_dates = fx_observation_dates(rates) if charts else {}
    quoted = defaultdict(set)
    for day, key, code in prices:
        holding = data['holdings'].get(key)
        if holding and data['accounts'][holding['account']]['currency'] == code:
            quoted[day].add(key)
    result = dict.fromkeys('opening closing external gain fx_gain fees market xirr twr'.split())
    points, missing = [], []
    result.update(start=start, end=end, points=points, missing=missing, scale=D(1))
    previous = {}
    previous_unrealized = {}
    samples = []
    attribution = expenses = gross = D(0)
    for day in sorted(d for d in dates | quoted.keys() | cash_dates.keys() if start <= d <= end):
        ledger = calculate(deepcopy(data), day)
        if day not in dates:
            held_quote = any(ledger['holdings'].get(key, {}).get('units') for key in quoted[day])
            cash_only_quote = (day in cash_dates
                               and not any(asset['units'] for asset in ledger['holdings'].values())
                               and has_cash_observation(ledger['accounts'], cash_dates[day]))
            if not (held_quote or cash_only_quote):
                continue
        balances, flows, costs = (defaultdict(D) for _ in range(3))
        errors = set()
        investments, brokerage, unrealized, contributed_gain, realized, distributions = (
            defaultdict(D) for _ in range(6))
        unpriced_units = unpriced_flow = False
        for account in ledger['accounts'].values():
            code = account['currency']
            if account['current_cash_balance'] is None:
                errors.add('opening cash for ' + account['name'])
                continue
            balances[code] += account['current_cash_balance']
            if charts and any(word in account['type'].casefold().split()
                              for word in ('brokerage', 'investment', 'broker', 'trading')):
                brokerage[code] += account['current_cash_balance']
            if not account.get('cash_baseline_date') and day == account['opening_balance_date']:
                flows[code] += D(account['opening_balance'])
        for key, asset in ledger['holdings'].items():
            code = asset['currency']
            units = asset['units']
            contributed = D(asset['opening_units']) if day == asset['date'] and day != start else D(0)
            if units or contributed:
                price = prices.get((day, key, code))
                if price is None:
                    errors.add(code + ' price for ' + asset['symbol'] + ' #' + key)
                    unpriced_units |= bool(units)
                    unpriced_flow |= bool(contributed)
                    continue
                balances[code] += units * price
                flows[code] += contributed * price
                if charts:
                    investments[code] += units * price
                    unrealized[code] += units * price - asset['market_basis']
                    if contributed:
                        contributed_gain[code] += contributed * (price - D(asset['unit_cost'])) - D(asset['opening_fees'])
        for kind, sign in [('income', 1), ('expenses', -1)]:
            for row in ledger[kind].values():
                if day == row['date']:
                    flows[row['currency']] += sign * D(row['amount'])
        for row in ledger['transactions'].values():
            if day == row['date']:
                if row['action'] in ('DEPOSIT', 'WITHDRAWAL'):
                    flows[row['currency']] += row['net_cash']
                elif row['action'] in ('BUY', 'SELL'):
                    costs[row['currency']] += D(row['fees'])
                    if charts:
                        realized[row['currency']] += row['market_realized']
                elif charts:
                    distributions[row['currency']] += row['distribution']
        for row in conversions:
            if day == row['date']:
                costs[row['base']] += D(row['fee'])
        if day == start:
            flows.clear()
            costs.clear()
        nav = flow = D(0)
        day_fx = day_gross = day_fees = D(0)
        for code in set(balances) | set(previous) | set(costs) | set(flows):
            prior = previous.get(code, D(0))
            if not any((prior, balances[code], flows[code], costs[code])):
                continue
            rate = reporting.fx(rates, day, code)
            if rate is None:
                errors.add('verified ' + code + ' to SGD')
                continue
            if prior:
                old = reporting.fx(rates, points[-1][0], code)
                if old is not None:
                    day_fx += prior * (rate - old)
            nav += balances[code] * rate
            flow += flows[code] * rate
            day_fees += costs[code] * rate
            if day != start:
                day_gross += (balances[code] - prior - flows[code] + costs[code]) * rate
        attribution += day_fx
        expenses += day_fees
        gross += day_gross
        previous = balances
        if errors:
            missing.append(day + ' needs ' + ', '.join(sorted(errors)))
            nav = flow = None
        else:
            result['scale'] = max(result['scale'], abs(nav))
        points.append((day, nav, flow))
        if charts:
            components = None
            if samples and samples[-1]['nav'] is not None and nav is not None:
                change = {code: unrealized[code] - previous_unrealized.get(code, D(0)) - contributed_gain[code]
                          for code in set(unrealized) | set(previous_unrealized) | set(contributed_gain)}
                sales, marks, income = (sample_totals(values, rates, day)
                                        for values in (realized, change, distributions))
                if None not in (sales, marks, income):
                    execution = day_gross - sales - marks - income
                    net = nav - samples[-1]['nav'] - flow
                    components = [sales, marks, income, day_fx, -day_fees, execution, net]
            samples.append(dict(day=day, nav=nav, flow=None if unpriced_flow else sample_totals(flows, rates, day),
                                holdings=None if unpriced_units else sample_totals(investments, rates, day),
                                brokerage=None if any(a['current_cash_balance'] is None for a in ledger['accounts'].values())
                                else sample_totals(brokerage, rates, day), components=components))
            previous_unrealized = unrealized
    opening, closing = points[0][1], points[-1][1]
    result.update(opening=opening, closing=closing)
    if charts:
        result['charts'] = chart_data(samples)
    if missing or start == end:
        return result
    external = sum(flow for _, _, flow in points)
    result.update(external=external, gain=closing-opening-external,
                  fx_gain=attribution, fees=expenses, market=gross)
    investor = [(date.fromisoformat(start), -opening)]
    investor.extend((date.fromisoformat(day), -flow) for day, _, flow in points if flow)
    investor.append((date.fromisoformat(end), closing))
    result['xirr'], result['x_note'] = xirr(investor)
    result['twr'], result['t_note'] = twr((nav, flow) for _, nav, flow in points)
    return result
