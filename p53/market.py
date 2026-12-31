"""Local market refresh, auditable price observations and positions-only snapshots."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
import json
from threading import Lock, Thread
from time import sleep
from zoneinfo import ZoneInfo

import httpx

from services.fx_observations import fetch_rates
from p53.special_prices import AMUNDI_ISIN, SCHRODER_ISIN, special_observation

# Review keys bind the accepted instrument to its currency and provider exchange.
SYMBOLS = {
    ('M1GU', 'SGD'): ('M1GU.SI', 'SES', 'SGX'),
    ('T82U', 'SGD'): ('T82U.SI', 'SES', 'SGX'),
    ('AIY', 'SGD'): ('AIY.SI', 'SES', 'SGX'),
    ('SOL', 'SGD'): ('SOL-USD', 'CCC', 'Crypto reference', 'USD'),
    ('ADA', 'SGD'): ('ADA-USD', 'CCC', 'Crypto reference', 'USD'),
    ('ETH', 'SGD'): ('ETH-USD', 'CCC', 'Crypto reference', 'USD'),
    ('ETHA', 'USD'): ('ETHA', 'NMS', 'Nasdaq'),
    ('SOLZ', 'USD'): ('SOLZ', 'NMS', 'Nasdaq'),
    ('TLT', 'USD'): ('TLT', 'NMS', 'Nasdaq'),
    ('NOW', 'USD'): ('NOW', 'NYQ', 'NYSE'),
    ('URA', 'USD'): ('URA', 'PCX', 'NYSE Arca'),
    ('AAA', 'SGD'): (AMUNDI_ISIN, 'Amundi NAV', 'Amundi daily NAV'),
    ('SCH SG', 'SGD'): ('0P00006G0K.SI', 'Schroder NAV', 'Schroder daily NAV ' + SCHRODER_ISIN),
    ('MATIC', 'SGD'): ('POL-USD', 'Coinbase', 'Coinbase POL/USD ? converted 1:1', 'USD'),
    ('ASB', 'MYR'): ('ASB', 'ASNB', 'ASNB fixed unit price'),
}
SG = ZoneInfo('Asia/Singapore')


def inventory(data):
    return {h['id']: {'ticker': h['ticker'], 'class': h['asset_class'], 'currency': h['currency'],
                      'asset_id': h['asset_id'],
                      'mapping': SYMBOLS.get((h['ticker'].upper(), h['currency'])),
                      'reason': 'No reviewed provider mapping'}
            for h in data['holdings'].values()}


def collect(items, now, quote=None):
    if quote is None:
        from services.market_price_service import MarketPriceService
        def quote(symbol, currency, exchange, when):
            if exchange in {'Amundi NAV', 'Schroder NAV', 'Coinbase', 'ASNB'}:
                return special_observation(symbol, currency, exchange, when)
            return MarketPriceService.closing_observation(symbol, currency, exchange, when)
    today = now.astimezone(SG).date()
    needed = {currency for _, currency, _ in items if currency != 'SGD'}

    def price(item):
        symbol, currency, exchange = item
        try:
            return item, quote(symbol, currency, exchange, now), None
        except Exception as error:
            return item, None, type(error).__name__

    with ThreadPoolExecutor(max_workers=4) as pool:
        priced = list(pool.map(price, sorted(items)))
    observations = {key: result for key, result, _ in priced if result is not None}
    failures = {key[0]: error for key, _, error in priced if error}
    fx_rows = {}
    with httpx.Client(timeout=8, trust_env=False) as client:
        queries = [(currency, None) for currency in sorted(needed | {'USD', 'MYR', 'HKD'})]
        queries.extend(sorted({(currency, date.fromisoformat(day))
                               for (_, currency, _), (day, _) in observations.items() if currency != 'SGD'}))
        for currency, day in queries:
            if day is not None and (currency, day.isoformat()) in fx_rows:
                continue
            try:
                row, = fetch_rates(client, today, (currency,), observation_day=day)
                fx_rows[currency, row['rate_date']] = row
            except (httpx.HTTPError, ValueError, TypeError, KeyError) as error:
                failures[f'{currency}/SGD' + (f' {day}' if day else '')] = type(error).__name__
    return observations, list(fx_rows.values()), failures


def summary(rows):
    priced = [row for row in rows if row['sgd_value'] is not None]
    total = sum((row['sgd_value'] for row in priced), Decimal(0))
    allocation = defaultdict(Decimal)
    if total:
        for row in priced:
            allocation[row['asset_class']] += row['sgd_value'] * 100 / total
    basis = sum((row.get('translated_basis', Decimal(0)) for row in priced), Decimal(0))
    return dict(covered=len(priced), total=len(rows), known_sgd=total if priced else None,
                translated_basis=basis if priced else None, translated_gain=total - basis if priced else None,
                portfolio_sgd=total if len(priced) == len(rows) and rows else None,
                allocation=dict(allocation))


class Market:
    def __init__(self, store, instruments):
        self.store, self.instruments = store, instruments
        self.lock = Lock()

    def state(self):
        with self.store.open() as db:
            row, = db.execute('SELECT payload FROM p53_market_settings WHERE singleton').fetchone()
            last = db.execute('SELECT payload,captured_at FROM p53_valuation_snapshots ORDER BY captured_at DESC LIMIT 1').fetchone()
        return row, dict(last[0], captured_at=last[1]) if last else None

    def settings(self, hours):
        if hours not in (0, 6, 12, 24, 48):
            raise ValueError('Choose one of the listed update intervals.')
        with self.store.open(write=True) as db, db:
            current, = db.execute('SELECT payload FROM p53_market_settings WHERE singleton').fetchone()
            current['hours'] = hours
            db.execute('UPDATE p53_market_settings SET payload=? WHERE singleton', (json.dumps(current),))

    def refresh(self):
        if not self.lock.acquire(blocking=False):
            return False
        try:
            Thread(target=self._run, daemon=True, name='p53-market-refresh').start()
        except Exception:
            self.lock.release()
            raise
        return True

    def refresh_if_stale(self, now=None):
        now = now or datetime.now(timezone.utc)
        if self.lock.locked():
            return False
        settings, snapshot = self.state()
        captured = snapshot and snapshot['captured_at']
        if captured and now - datetime.fromisoformat(captured) < timedelta(hours=24):
            return False
        attempted = settings.get('last_attempt')
        if attempted and now - datetime.fromisoformat(attempted) < timedelta(minutes=30):
            return False
        return self.refresh()

    def scheduler(self):
        def loop():
            while True:
                try:
                    settings, _ = self.state()
                    if settings['hours']:
                        last = settings.get('last_attempt')
                        if not last or (datetime.now(timezone.utc) - datetime.fromisoformat(last)).total_seconds() >= settings['hours'] * 3600:
                            self.refresh()
                except Exception:
                    # Database can be unavailable during local startup or shutdown.
                    pass
                sleep(60)
        Thread(target=loop, daemon=True, name='p53-market-schedule').start()

    def _run(self):
        try:
            self.update(datetime.now(timezone.utc))
        except Exception as error:
            with self.store.open(write=True) as db, db:
                current, = db.execute('SELECT payload FROM p53_market_settings WHERE singleton').fetchone()
                current.update(last_attempt=datetime.now(timezone.utc).isoformat(), error=type(error).__name__)
                db.execute('UPDATE p53_market_settings SET payload=? WHERE singleton', (json.dumps(current),))
        finally:
            self.lock.release()

    def positions(self, db, day):
        import preview
        ledger = {name: {} for name in preview.schema}
        for identifier, kind, payload in db.execute('SELECT id,kind,data FROM records'):
            ledger[kind][str(identifier)] = json.loads(payload)
        return preview.calculate(ledger, as_of=day, connection=db)['holdings']

    def valuation(self, db, day, holdings):
        import reporting

        as_of = date.fromisoformat(day)
        book = reporting.rates(db)
        result = {}
        for key, holding in holdings.items():
            code, ticker = holding['currency'], holding['symbol']
            manual = db.execute('SELECT date,price,source FROM prices WHERE holding=? AND currency=? AND date<=? ORDER BY date DESC LIMIT 1',
                                (key, code, day)).fetchone()
            automatic = db.execute(
                'SELECT day,price,source FROM p53_provider_marks WHERE holding=? AND ticker=? AND currency=? AND day<=? ORDER BY day DESC LIMIT 1',
                (key, ticker, code, day)).fetchone()
            selected = max((row for row in (manual, automatic) if row), key=lambda row: row[0], default=None)
            observed, price, source = selected if selected else (None, None, None)
            age = (as_of - date.fromisoformat(observed)).days if observed else None
            freshness = 'Missing' if age is None else 'Current' if age == 0 else 'Earlier date' if age <= 7 else 'Stale'
            price = Decimal(price) if price is not None and age <= 7 else None
            rate = reporting.fx(book, observed, code) if price is not None else None
            fx_day = observed if rate is not None and code != 'SGD' else None
            if price is not None and source == 'ASNB fixed transaction price policy' and rate is None:
                matches = [(d, value) for (d, currency), value in book.items()
                           if currency == code and 0 <= (as_of - date.fromisoformat(d)).days <= 7]
                if matches:
                    fx_day, rate = max(matches)
            units, basis = holding['units'], holding['basis']
            value = price * units if price is not None else (Decimal(0) if not units else None)
            gain = value - basis if value is not None else None
            sgd = value * rate if value is not None and rate is not None else (Decimal(0) if not units else None)
            result[key] = dict(symbol='POL (formerly MATIC)' if ticker.upper() == 'MATIC' and source and
                               source.startswith('Coinbase POL/') else ticker,
                               asset_class=holding['asset_class'], currency=code, units=units, basis=basis,
                               price=price, quote_day=observed, freshness=freshness, source=source,
                               fx=rate, fx_day=fx_day, value=value, gain=gain,
                               translated_basis=basis * rate if rate is not None else (Decimal(0) if not units else None),
                               return_pct=gain * 100 / basis if gain is not None and basis else None,
                               sgd_value=sgd)
        return result

    def history(self, db, start, end):
        return {day: Decimal(value) if value is not None else None for day, value in db.execute(
            """SELECT DISTINCT ON (day) day, payload->'coverage'->>'portfolio_sgd'
               FROM p53_valuation_snapshots WHERE day>=? AND day<=? ORDER BY day,captured_at DESC""",
            (start, end))}

    def update(self, now, fetch=collect):
        import reporting

        day = now.astimezone(SG).date().isoformat()
        with self.store.open() as db:
            opening = self.positions(db, day)
        mappings = {}
        for key, holding in opening.items():
            item = self.instruments.get(holding.get('source_id'))
            match = item and item['mapping']
            if match and holding['symbol'].upper() == item['ticker'].upper() and holding['currency'] == item['currency']:
                mappings[key] = (match[0], match[3] if len(match) > 3 else item['currency'], match[1])
        prices, fx_rows, failures = fetch(set(mappings.values()), now)
        captured = now.isoformat()
        with self.store.open(write=True) as db, db:
            for row in fx_rows:
                if db.execute("SELECT 1 FROM fx_rates WHERE date=? AND base='SGD' AND quote=?",
                              (row['rate_date'], row['from_currency'])).fetchone():
                    continue
                db.execute("""INSERT INTO fx_rates(date,base,quote,rate,source,status,updated_utc)
                           VALUES(?,?,?,?,?,'Verified',?) ON CONFLICT DO NOTHING""",
                           (row['rate_date'], row['from_currency'], 'SGD', row['exchange_rate'], row['remarks'], captured))
            holdings = self.positions(db, day)
            book = reporting.rates(db)
            for key, holding in holdings.items():
                if not holding['units']:
                    continue
                code = holding['currency']
                mapping = mappings.get(key)
                prior = opening.get(key)
                if not prior or (prior['symbol'], prior['currency']) != (holding['symbol'], code):
                    mapping = None
                observation = prices.get(mapping)
                price_source = None
                if mapping:
                    identifier, _, provider = mapping
                    price_source = {
                        'Amundi NAV': 'Amundi issuer NAV ' + AMUNDI_ISIN,
                        'Schroder NAV': 'Yahoo Finance fund NAV ' + SCHRODER_ISIN,
                        'Coinbase': 'Coinbase POL/USD close',
                        'ASNB': 'ASNB fixed transaction price policy',
                    }.get(provider, 'Yahoo Finance ' + identifier)
                if observation and mapping[1] != code:
                    conversion = reporting.fx(book, observation[0], mapping[1]) if code == 'SGD' else None
                    if conversion is None:
                        observation = None
                    else:
                        price_source += f' ? {observation[1]} USD ? {conversion} USD/SGD on {observation[0]}'
                        observation = (observation[0], observation[1] * conversion)
                if observation and observation[0] <= day:
                    db.execute("""INSERT INTO p53_provider_marks(holding,ticker,currency,day,price,source)
                               VALUES(?,?,?,?,?,?) ON CONFLICT DO NOTHING""",
                               (key, holding['symbol'], code, observation[0], str(observation[1]), price_source))
                    if observation[0] >= holding['date']:
                        db.execute("""INSERT INTO prices(date,holding,price,source,currency)
                                   VALUES(?,?,?,?,?) ON CONFLICT DO NOTHING""",
                                   (observation[0], key, str(observation[1]), price_source, code))
            result = [row for row in self.valuation(db, day, holdings).values() if row['units']]
            payload = dict(rows=result, coverage=summary(result), failures=failures)
            encoded = json.dumps(payload, default=str, sort_keys=True)
            fingerprint = sha256(encoded.encode()).hexdigest()
            db.execute("""INSERT INTO p53_valuation_snapshots(day,evidence,captured_at,payload)
                       VALUES(?,?,?,?) ON CONFLICT DO NOTHING""", (day, fingerprint, captured, encoded))
            settings, = db.execute('SELECT payload FROM p53_market_settings WHERE singleton').fetchone()
            settings.update(last_attempt=captured, error=None, prices_received=len(prices), fx_received=len(fx_rows))
            db.execute('UPDATE p53_market_settings SET payload=? WHERE singleton', (json.dumps(settings),))
        return payload
