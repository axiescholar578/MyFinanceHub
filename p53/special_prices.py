"""Reviewed NAV, POL/USD close and ASB fixed-policy observations."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import json
import re
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup
import httpx

AMUNDI_ISIN = 'LU2420246055'
SCHRODER_ISIN = 'SG9999000343'
AMUNDI_NAV = 'https://www.amundi.com.sg/product-services/fdr/share/v3/isin/' + AMUNDI_ISIN
ASNB_PRODUCT = 'https://www.asnb.com.my/product/amanah-saham-bumiputera'
POL_PRODUCT = 'https://api.exchange.coinbase.com/products/POL-USD'
SG = ZoneInfo('Asia/Singapore')


def select_recent(points, as_of, *, completed_only=False):
    accepted = {}
    for day, value in points:
        day = date.fromisoformat(day)
        value = Decimal(str(value))
        age = (as_of - day).days
        if (1 if completed_only else 0) <= age <= 7 and value.is_finite() and value > 0:
            if day in accepted and accepted[day] != value:
                raise ValueError('Conflicting provider observations for the same date.')
            accepted[day] = value
    if not accepted:
        raise ValueError('No recent validated observation.')
    day = max(accepted)
    return day.isoformat(), accepted[day]


def amundi_nav(client, now):
    response = client.post(AMUNDI_NAV, json={'fields': ['isin', 'currency', 'navHistory']})
    response.raise_for_status()
    row, = json.loads(response.content, parse_float=Decimal)
    if row['isin'] != AMUNDI_ISIN or row['currency']['iso3Code'] != 'SGD':
        raise ValueError('Unexpected Amundi share class or denomination.')
    points = [(item['date'], item['value']) for item in row['navHistory']
              if item.get('currency', {}).get('iso3Code') == 'SGD']
    return select_recent(points, now.astimezone(SG).date())


def schroder_nav(now):
    import yfinance as yf

    symbol = '0P00006G0K.SI'
    fund = yf.Ticker(symbol)
    prices = fund.history(period='5d', interval='1d', auto_adjust=False, actions=False, timeout=7)
    metadata = fund.get_history_metadata()
    if tuple(metadata.get(key) for key in ('symbol', 'currency', 'instrumentType', 'longName')) != (
        symbol, 'SGD', 'MUTUALFUND', 'Schroder Singapore Trust SGD A Dis',
    ):
        raise ValueError('Unexpected Schroder share class or denomination.')
    return select_recent([(stamp.date().isoformat(), amount) for stamp, amount in prices['Close'].items()],
                         now.astimezone(SG).date())


def pol_close(client, now):
    response = client.get(POL_PRODUCT)
    response.raise_for_status()
    product = response.json()
    if tuple(product.get(key) for key in ('id', 'base_currency', 'quote_currency')) != ('POL-USD', 'POL', 'USD'):
        raise ValueError('Unexpected Coinbase asset or quote currency.')
    end = now.astimezone(timezone.utc).date()
    response = client.get(POL_PRODUCT + '/candles', params={
        'granularity': 86400, 'start': (end - timedelta(days=7)).isoformat(), 'end': end.isoformat(),
    })
    response.raise_for_status()
    candles = json.loads(response.content, parse_float=Decimal)
    points = [(datetime.fromtimestamp(row[0], timezone.utc).date().isoformat(), row[4]) for row in candles]
    return select_recent(points, end, completed_only=True)


def asb_policy(client, now):
    response = client.get(ASNB_PRODUCT)
    response.raise_for_status()
    text = ' '.join(BeautifulSoup(response.content, 'html.parser').stripped_strings)
    matches = re.findall(r'Price per Unit\s*:\s*RM\s*(\d+\.\d{2})\b', text, re.I)
    if 'Amanah Saham Bumiputera' not in text or set(matches) != {'1.00'}:
        raise ValueError('ASNB fixed price policy could not be verified.')
    return now.astimezone(SG).date().isoformat(), Decimal('1.00')


def special_observation(symbol, currency, exchange, now):
    if (symbol, currency, exchange) == ('0P00006G0K.SI', 'SGD', 'Schroder NAV'):
        return schroder_nav(now)
    with httpx.Client(timeout=12, trust_env=False) as client:
        if (symbol, currency, exchange) == (AMUNDI_ISIN, 'SGD', 'Amundi NAV'):
            return amundi_nav(client, now)
        if (symbol, currency, exchange) == ('POL-USD', 'USD', 'Coinbase'):
            return pol_close(client, now)
        if (symbol, currency, exchange) == ('ASB', 'MYR', 'ASNB'):
            return asb_policy(client, now)
    raise ValueError('Unreviewed NAV or fixed-policy mapping.')
