"""Review owner-scoped exports and rehearse an atomic import into the P50 ledger."""
import argparse
from datetime import date
from hashlib import sha256
import json
from pathlib import Path
from uuid import UUID

from p49.integration.migration_review import TABLES, amount, positive_id, review_export


RECEIPT_PAGE = 'p51-reviewed-import'
METADATA = {
    'accounts': ('platform',),
    'income': ('source', 'category', 'notes'),
    'expenses': ('category', 'subcategory', 'description', 'notes'),
    'transactions': ('notes',),
    'transfers': ('notes',),
    'conversions': ('notes',),
}


def distinct_keys(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f'Duplicate JSON field {key!r}.')
        obj[key] = value
    return obj


def read_export(path):
    with path.open(encoding='utf-8') as stream:
        return json.load(stream, object_pairs_hook=distinct_keys)


def inspect_export(export, owner_id):
    """Review an explicit single-owner inventory without opening a database."""
    owner_id = str(UUID(str(owner_id)))
    if not isinstance(export, dict):
        raise ValueError('Supply a JSON export object.')
    review = review_export(export, owner_id)
    issues = review['issues']
    counts = {}
    rows = {}

    def flag(table, row_id, code, message, correction):
        issues.append(dict(record_type=table, record_id=row_id, code=code,
                           message=message, correction=correction, blocking=True))

    for table in (*TABLES, 'budgets'):
        group = export.get(table)
        counts[table] = len(group) if isinstance(group, list) else None
        rows[table] = {}
        if not isinstance(group, list):
            flag(table, None, 'inventory_missing', 'A source section is missing or invalid.',
                 'Supply its full row list. Use an explicit empty list for verified empty inventory.')
            continue
        for row in group:
            key = positive_id(row.get('id')) if isinstance(row, dict) else None
            if not key or str(row.get('user_id')) != owner_id:
                flag(table, key, 'unverified_row', 'The stable identifier or owner does not match the requested export.',
                     'Recover the original row identifier and prepare a single-owner export.')
                continue
            if key in rows[table]:
                flag(table, key, 'duplicate_source_id', 'The source identifier occurs more than once.',
                     'Resolve the duplicate against the source records.')
            rows[table][key] = row
            for field in METADATA.get(table, ()):
                if field in row and row[field] is not None and not isinstance(row[field], str):
                    flag(table, key, 'invalid_metadata', f'The {field} metadata is not text.',
                         'Supply the original text or leave an unsupported field empty.')

    seen_budget = set()
    for key, row in rows['budgets'].items():
        month = row.get('month')
        category = row.get('category')
        cap = amount(row.get('limit'))
        try:
            valid_month = isinstance(month, str) and date.fromisoformat(month + '-01').isoformat()[:7] == month
        except ValueError:
            valid_month = False
        if not valid_month or not isinstance(category, str) or not category.strip() or cap is None or cap <= 0:
            flag('budgets', key, 'invalid_budget', 'The monthly budget fields are invalid.',
                 'Recover the original month, category and positive limit.')
            continue
        if row.get('currency') != 'SGD':
            flag('budgets', key, 'unsupported_budget_currency', 'The source budget currency lacks a supported SGD mapping.',
                 'Verify the original currency. P50 supports SGD budget comparisons.')
        pair = (month, category.strip().casefold())
        if pair in seen_budget:
            flag('budgets', key, 'duplicate_budget', 'This category already has a budget for the month.',
                 'Resolve duplicate limits against the original budget records.')
        seen_budget.add(pair)

    if issues:
        review.update(status='Blocked', batch=None, prices=[], fx=[])
    else:
        review['source_rows'] = rows
    review['counts'] = counts
    return review


def public_review(review):
    return {key: review[key] for key in ('status', 'counts', 'issues', 'accounts', 'positions', 'valuations')}


def import_export(store, owner_id, batch_key, export):
    """Import one reviewed source into an empty, already bound owner store. Retry returns the same source map."""
    if not isinstance(batch_key, str) or not batch_key.strip() or len(batch_key) > 160:
        raise ValueError('Supply a stable import key of up to 160 characters.')
    owner_id = str(UUID(str(owner_id)))
    digest = sha256(json.dumps([owner_id, export], sort_keys=True,
                              separators=(',', ':'), allow_nan=False).encode()).hexdigest()
    token = sha256(json.dumps([owner_id, batch_key]).encode()).hexdigest()[:32]
    review = inspect_export(export, owner_id)
    if review['batch'] is None:
        raise ValueError('Resolve the blocking export findings before importing.')
    with store.open(write=True) as db, db:
        receipt = db.execute('select target from create_submissions where page=? and token=?',
                             (RECEIPT_PAGE, token)).fetchone()
        if receipt:
            saved = json.loads(receipt[0])
            if (saved['owner'], saved['key'], saved['digest']) != (owner_id, batch_key, digest):
                raise ValueError('The import key already identifies a different export.')
            return False, saved['mapping']
        for table in ('records', 'prices', 'fx_rates', 'conversions', 'create_submissions'):
            if db.execute(f'select 1 from {table} limit 1').fetchone():
                raise ValueError('A first import requires an empty owner store.')
        mapping = write_export(db, review)
        db.execute('insert into create_submissions(page,token,target) values(?,?,?)',
                   (RECEIPT_PAGE, token, json.dumps(dict(owner=owner_id, key=batch_key, digest=digest, mapping=mapping))))
    return True, mapping


def write_export(db, review):
    batch, source = review['batch'], review['source_rows']
    mapping = {table: {} for table in source}

    def record(table, key, **fields):
        cursor = db.execute('insert into records(kind,data) values(?,?)',
                            (table, json.dumps(fields, default=str)))
        target = str(cursor.lastrowid)
        mapping[table][str(key)] = target
        return target

    def text(row, field, fallback=''):
        value = row.get(field)
        return value if value is not None else fallback

    accounts = {}
    for a in batch['accounts']:
        key = a['id']
        accounts[key] = record('accounts', key, name=a['name'], platform=text(source['accounts'][key], 'platform'),
                               type=a['account_type'], currency=a['currency'], opening_balance=a['opening_cash'],
                               opening_balance_date=a['opened_on'])

    holdings = {}
    for p in batch['positions']:
        key = p['id']
        holdings[key] = record('holdings', key, date=p['opened_on'], account=accounts[p['account_id']],
                               symbol=p['symbol'], asset_class=p['asset_class'], opening_units=p['opening_units'],
                               unit_cost=p['opening_unit_cost'], opening_fees=p['opening_fees'], current_price=None)
    for key, row in source['budgets'].items():
        record('budgets', key, month=row['month'], category=row['category'].strip(), limit=amount(row['limit']))

    by_sequence = {positive_id(row['sequence']): (table, key, row)
                   for table in ('income', 'expenses', 'transfers', 'conversions', 'transactions')
                   for key, row in source[table].items()}
    for e in batch['events']:
        table, key, row = by_sequence[e['sequence']]
        day, label = e['day'], e['label']
        account, cash = accounts[e['account_id']], e['cash']
        notes = text(row, 'notes')
        if table == 'income':
            record(table, key, date=day, source=text(row, 'source', label), category=text(row, 'category'),
                   amount=cash, notes=notes, account=account)
        elif table == 'expenses':
            record(table, key, date=day, category=text(row, 'category'), amount=cash, notes=notes,
                   account=account, description=text(row, 'description', label), subcategory=text(row, 'subcategory'))
        elif table == 'transfers':
            record(table, key, date=day, from_account=account, to_account=accounts[e['target_id']],
                   amount=cash, notes=text(row, 'notes', label))
        elif table == 'conversions':
            cursor = db.execute('''insert into conversions(date,from_account,to_account,amount,rate,fee,notes,base,quote,received)
                                   values(?,?,?,?,?,?,?,?,?,?) returning id''',
                                (str(day), account, accounts[e['target_id']], str(cash), str(e['execution_rate']),
                                 str(e['fee']), text(row, 'notes', label), e['currency'], e['target_currency'],
                                 str(e['received'])))
            mapping[table][str(key)] = str(cursor.fetchone()[0])
        else:
            record(table, key, date=day, holding=holdings[e['position_id']], action=e['kind'], units=e['units'],
                   price=e['price'], fees=e['fee'], cash=cash, notes=text(row, 'notes', label), account=account,
                   currency=e['currency'])

    price_ids = {(positive_id(row['holding_id']), row['date']): key for key, row in source['prices'].items()}
    fx_ids = {(row['date'], row['base'].strip(), row['quote'].strip()): key for key, row in source['fx'].items()}
    for table in ('prices', 'fx'):
        for mark in review[table]:
            day, evidence = str(mark['day']), mark['evidence']
            if table == 'prices':
                position = mark['position_id']
                key = price_ids[position, day]
                cursor = db.execute('insert into prices(date,holding,price,source,currency) values(?,?,?,?,?) returning id',
                                    (day, holdings[position], str(mark['price']), evidence, mark['currency']))
            else:
                base, quote = mark['base'], mark['quote']
                key = fx_ids[day, base, quote]
                cursor = db.execute('''insert into fx_rates(date,base,quote,rate,source,status,updated_utc)
                                       values(?,?,?,?,?,'Verified',?) returning id''',
                                    (day, base, quote, str(mark['rate']), evidence, mark['verified_at'].isoformat()))
            mapping[table][str(key)] = str(cursor.fetchone()[0])
    # An asset may back several holdings. Keep its source relationship instead of choosing one target holding.
    mapping['assets'] = {str(key): [] for key in source['assets']}
    for key, row in source['holdings'].items():
        mapping['assets'][str(positive_id(row['asset_id']))].append(holdings[key])
    return mapping


def main():
    parser = argparse.ArgumentParser(description='Read-only preview of a local reviewed export.')
    parser.add_argument('--export', type=Path, required=True)
    parser.add_argument('--owner', required=True)
    args = parser.parse_args()
    review = inspect_export(read_export(args.export), args.owner)
    print(json.dumps(public_review(review), indent=2, default=str))
    return 0 if review['status'] == 'Ready' else 1


if __name__ == '__main__':
    raise SystemExit(main())
