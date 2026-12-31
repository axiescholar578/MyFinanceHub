"""Map accepted legacy rows into report-only view models for the P53 ledger."""
from decimal import Decimal


def household(source):
    result = {}
    for table, date_field in (('income', 'income_date'), ('expenses', 'transaction_date')):
        result[table] = {
            '-' + key: dict(
                date=row[date_field], amount=row['amount'], currency=row.get('currency') or 'SGD',
                source=row.get('source', ''), category=row['category'], description=row.get('description', ''),
                subcategory=row.get('subcategory', ''), notes=row.get('remarks', ''), account='',
                source_id=key, legacy=True)
            for key, row in source[table].items()
        }
    result['budgets'] = {
        '-' + key: dict(month=row['month'][:7], category=row['category'], limit=row['budget_amount'],
                        source_id=key, legacy=True)
        for key, row in source['budgets'].items()
    }
    return result


def investments(source):
    rows = []
    for key, row in source['transactions'].items():
        asset = source['assets'][row['asset_id']]
        account = source['accounts'][row['account_id']]
        currency = row.get('currency') or asset['currency']
        if not row.get('currency') and currency != account['base_currency']:
            currency = None
        action = row['transaction_type'].upper()
        units, price, fees = (Decimal(row[k]) if row[k] else None for k in ('quantity', 'price', 'fees'))
        gross = units * price if action in ('BUY', 'SELL') and units is not None and price is not None else None
        cash = Decimal(row['cash_amount']) if row['cash_amount'] else None
        if action == 'BUY':
            net = -gross - fees if gross is not None and fees is not None else None
        elif action == 'SELL':
            net = gross - fees if gross is not None and fees is not None else None
        else:
            net = (-cash if action == 'WITHDRAWAL' and cash is not None else cash)
        distribution = cash if action in ('DIVIDEND', 'INTEREST') else Decimal(0)
        rows.append(dict(id='-' + key, source_id=key, legacy=True, date=row['transaction_date'], action=action,
                         asset=asset['ticker'], account_source_id=row['account_id'], account_name=account['account_name'],
                         currency=currency, units=units, price=price, fees=fees, gross=gross,
                         distribution=distribution, net_cash=net, realized=None, sgd_realized=None, sgd_cash=None,
                         fx_rate=Decimal(row['exchange_rate']) if row['exchange_rate'] else None, notes=row['remarks']))
    return rows


def legacy_views(source):
    data = household(source)
    data['trades'] = investments(source)
    data['fx'] = {
        '-' + key: dict(date=row['rate_date'], base=row['from_currency'], quote=row['to_currency'],
                        rate=row['exchange_rate'], source=row.get('remarks') or 'Accepted legacy record',
                        status='Legacy observation', updated_utc=None, source_id=key, legacy=True)
        for key, row in source['exchange_rates'].items()
    }
    data['marks'] = [
        dict(source_id=key, symbol=row['ticker'], currency=row['currency'],
             price=Decimal(row['current_price']), value=Decimal(row['quantity']) * Decimal(row['current_price']))
        for key, row in source['holdings'].items() if row['current_price']
    ]
    return data
