"""Date presets and presentation data for independently evidenced portfolio closes."""
from calendar import monthrange
from collections import defaultdict
from copy import deepcopy
from datetime import date
from decimal import Decimal as D

from reporting import convert, fx
from reporting import rates as fx_rates


def preset_dates(first_day, last_day):
    end = date.fromisoformat(last_day)
    presets = {}
    for label, months in [('1M', 1), ('3M', 3), ('6M', 6), ('YTD', 0),
                          ('1Y', 12), ('3Y', 36), ('5Y', 60)]:
        if months:
            year, offset = divmod(end.year * 12 + end.month - 1 - months, 12)
            month = offset + 1
            start = date(year, month, min(end.day, monthrange(year, month)[1]))
        else:
            start = date(end.year - 1, 12, 31)
        presets[label] = max(first_day, start.isoformat())
    return {**presets, 'All': first_day}


def sample_totals(values, rates, day):
    amounts = [convert(amount, fx(rates, day, code)) for code, amount in values.items()]
    return None if None in amounts else sum(amounts, D(0))


def fx_observation_dates(rates):
    dates = defaultdict(set)
    for day, code in rates:
        dates[day].add(code)
    return dates


def has_cash_observation(accounts, codes):
    return any(account['currency'] in codes and account['current_cash_balance']
               for account in accounts.values())


def preset_close(db, data, calculate, reviewed_close):
    rates = fx_rates(db)
    cash_dates = fx_observation_dates(rates)
    quotes = defaultdict(set)
    for day, holding, code in db.execute('select date,holding,currency from prices where date>?', (reviewed_close,)):
        quotes[day].add((holding, code))
    for day in sorted((day for day in quotes.keys() | cash_dates.keys() if day > reviewed_close), reverse=True):
        snapshot = calculate(deepcopy(data), day)
        has_held_quote = any(asset['units'] and (key, asset['currency']) in quotes[day]
                             for key, asset in snapshot['holdings'].items())
        if not has_held_quote and not has_cash_observation(snapshot['accounts'], cash_dates[day]):
            continue
        if all(asset['sgd_value'] is not None for asset in snapshot['holdings'].values()) and all(
            convert(account['current_cash_balance'], fx(rates, day, account['currency'])) is not None
            for account in snapshot['accounts'].values()
        ):
            return day
    return reviewed_close


def chart_data(samples):
    growth, returns, years = [], [], {}
    opening = samples[0]['nav']
    cumulative, factor = D(0), D(1)
    previous_nav = None
    for index, sample in enumerate(samples):
        day, nav, flow = (sample[key] for key in ('day', 'nav', 'flow'))
        cumulative = None if cumulative is None or flow is None else cumulative + flow
        gain = None if any(value is None for value in (nav, opening, cumulative)) else nav - opening - cumulative
        if index:
            if (factor is None or nav is None or flow is None or previous_nav is None
                    or previous_nav <= 0 or nav - flow < 0):
                factor = None
            else:
                factor *= (nav - flow) / previous_nav
            year = day[:4]
            components = sample['components']
            if year not in years:
                years[year] = components
            elif years[year] is None or components is None:
                years[year] = None
            else:
                years[year] = [prior + current for prior, current in zip(years[year], components)]
        rate = (factor - 1) * 100 if factor is not None and nav is not None else None
        growth.append((day, nav, cumulative, sample['holdings'], sample['brokerage']))
        returns.append((day, rate, gain))
        previous_nav = nav

    def point(label, values):
        return [label, *(float(value) if value is not None else None for value in values)]

    return dict(growth=[point(day, values) for day, *values in growth],
                returns=[point(day, values) for day, *values in returns],
                annual=[point(year, values if values is not None else [None] * 7)
                        for year, values in years.items()])
