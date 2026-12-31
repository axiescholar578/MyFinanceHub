"""Offline P49.7 parser. Output is a candidate for review, never a verified mark."""
from datetime import date
from decimal import Decimal
import json
import re


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate JSON field or date. Supply a single unambiguous observation.')
        result[key] = value
    return result


def _invalid_number(value):
    raise ValueError('Non-finite number in JSON.')


def decode(text):
    """Keep decimal literals as their exact text, without binary float conversion."""
    if not text or len(text) > 200_000:
        raise ValueError('Supply up to 200,000 characters of provider JSON.')
    try:
        payload = json.loads(text, object_pairs_hook=_unique, parse_float=str,
                             parse_constant=_invalid_number)
    except (json.JSONDecodeError, RecursionError) as exc:
        raise ValueError('Invalid JSON. Check the example and try again.') from exc
    if not isinstance(payload, (dict, list)):
        raise ValueError('Expected a provider response object or FX list.')
    return payload


def candidate(provider, payload, day, instrument, currency, *, expected_currency=None):
    if not isinstance(day, str) or not re.fullmatch(r'\d{4}-\d\d-\d\d', day):
        raise ValueError('Use an ISO observation date.')
    if str(date.fromisoformat(day)) != day or day > str(date.today()):
        raise ValueError('Invalid observation day')
    if currency not in ('SGD', 'USD', 'MYR', 'HKD'):
        raise ValueError('Unsupported currency')
    if isinstance(payload, dict) and any(k in payload for k in ('Error Message', 'Information', 'Note', 'error')):
        raise ValueError('Provider error or quota response. No data was imported.')
    try:
        if provider == 'Frankfurter':
            if instrument not in ('SGD', 'USD', 'MYR', 'HKD') or instrument == currency:
                raise ValueError('Invalid pair')
            if isinstance(payload, list):
                matches = [item for item in payload
                           if (item['date'], item['base'], item['quote']) == (day, instrument, currency)]
                if len(matches) != 1:
                    raise ValueError('Expected exactly one FX rate for that date and pair.')
                payload = matches[0]
            if (payload['date'], payload['base'], payload['quote']) != (day, instrument, currency):
                raise ValueError('Missing or stale FX observation. Check the date and pair.')
            raw = payload['rate']
        elif provider == 'Alpha Vantage':
            # Daily metadata has no currency. Require a separately checked listing.
            if not instrument or payload['Meta Data']['2. Symbol'] != instrument or expected_currency != currency:
                raise ValueError('Check listing and currency')
            series = payload['Time Series (Daily)']
            if not isinstance(series, dict) or any(not isinstance(row, dict) for row in series.values()):
                raise ValueError('Incomplete provider response')
            adjustment_fields = {'5. adjusted close', '7. dividend amount', '8. split coefficient'}
            if any(adjustment_fields.intersection(row) for row in series.values()):
                raise ValueError('Use raw daily prices and verify splits separately.')
            if day not in series:
                raise ValueError('Missing or stale price. Choose an exact trading date.')
            raw = series[day]['4. close']
        else:
            raise ValueError('Unsupported provider')
    except (KeyError, TypeError) as exc:
        raise ValueError('Incomplete provider response') from exc
    if (not isinstance(raw, (str, int, Decimal)) or
            not re.fullmatch(r'[0-9]{1,12}(?:\.[0-9]{1,10})?', str(raw)) or Decimal(raw) <= 0):
        raise ValueError('Expected positive decimal text or exact JSON decimal')
    return dict(date=day, instrument=instrument, currency=currency, value=Decimal(raw),
                source=provider, status='Draft')
