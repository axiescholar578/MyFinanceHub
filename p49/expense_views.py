"""Prepare the integrated expense view from the existing cash-ledger replay."""
from collections import defaultdict
from datetime import date
from decimal import Decimal
import re
import unicodedata


STARTER_CATEGORIES = {
    'Food': ('Groceries', 'Dining'),
    'Housing': ('Rent', 'Utilities', 'Maintenance'),
    'Leisure': ('Entertainment', 'Hobbies'),
    'Petrol': ('Fuel',),
    'Shopping': ('Clothing', 'Household items'),
    'Transport': ('Public transit', 'Parking', 'Fuel'),
}
RECORD_SORTS = {
    'newest': 'Newest first', 'oldest': 'Oldest first',
    'amount': 'Highest amount first', 'category': 'Category name',
}
PAGE_SIZES = (10, 25, 50, 100)


def category_name(label):
    return unicodedata.normalize('NFC', ' '.join(label.split()))


def category_key(label):
    return category_name(label).casefold()


def expense_view(data, args, default_month, currency):
    """Keep whole-month reporting independent of the filtered record list."""
    rows = data['expenses']
    accounts = data['accounts']
    budgets = data['budgets']
    month = args.get('month', default_month)
    try:
        if not re.fullmatch(r'\d{4}-\d{2}', month):
            raise ValueError
        date.fromisoformat(month + '-01')
    except ValueError:
        month = default_month

    categories = {category_key(name): name for name in STARTER_CATEGORIES}
    for row in [*budgets.values(), *rows.values()]:
        categories.setdefault(category_key(row['category']), category_name(row['category']))
    category_names = sorted(categories.values(), key=str.casefold)
    subcategories = sorted({item for group in STARTER_CATEGORIES.values() for item in group}
                           | {r['subcategory'] for r in rows.values() if r.get('subcategory')}, key=str.casefold)

    category = category_key(args.get('category', ''))
    account = args.get('account', '')
    query = args.get('q', '').strip()
    search = query.casefold()
    order = args.get('sort', 'newest')
    if order not in RECORD_SORTS:
        order = 'newest'
    page_size = args.get('show', 10, type=int)
    if page_size not in PAGE_SIZES:
        page_size = 10
    start = args.get('from', '')
    end = args.get('to', '')
    errors = []
    try:
        if any(date.fromisoformat(day).isoformat() != day for day in (start, end) if day):
            raise ValueError
        if start and end and start > end:
            raise ValueError
    except ValueError:
        errors.append('Choose valid record dates in order. Showing records for the selected month.')
        start = end = ''

    amounts = defaultdict(Decimal)
    monthly_count = 0
    filtered = []
    for identifier, row in sorted(rows.items(), key=lambda item: (item[1]['date'], int(item[0])), reverse=True):
        if row['currency'] != currency:
            continue
        day = row['date']
        key = category_key(row['category'])
        in_month = day.startswith(month)
        amount = Decimal(row['amount'])
        if in_month:
            amounts[categories[key]] += amount
            monthly_count += 1
        in_range = (not start or day >= start) and (not end or day <= end) if start or end else in_month
        searchable = (row['category'], row.get('subcategory'), row.get('description'),
                      row.get('notes'), accounts.get(row['account'], {}).get('name'))
        if (in_range and (not category or category == key) and (not account or row['account'] == account)
                and any(search in (value or '').casefold() for value in searchable)):
            filtered.append((identifier, row))

    if order == 'oldest':
        filtered.reverse()
    elif order == 'amount':
        filtered.sort(key=lambda item: Decimal(item[1]['amount']), reverse=True)
    elif order == 'category':
        filtered.sort(key=lambda item: category_key(item[1]['category']))
    count = len(filtered)
    page_count = max(1, (count + page_size - 1) // page_size)
    page_index = min(page_count, max(1, args.get('page', 1, type=int)))
    offset = (page_index - 1) * page_size
    monthly_total = sum(amounts.values(), Decimal(0))
    breakdown = [(name, amount, amount * 100 / monthly_total)
                 for name, amount in sorted(amounts.items(), key=lambda item: (-item[1], item[0].casefold()))]
    return dict(month=month, category=category, account=account, query=query, start=start, end=end, errors=errors,
                categories=category_names, subcategories=subcategories, currency=currency,
                accounts=accounts, order=order, sort_options=RECORD_SORTS, page_sizes=PAGE_SIZES,
                page_size=page_size, page_count=page_count, page_index=page_index, count=count,
                filter_params={'month': month, 'currency': currency, 'category': category, 'account': account,
                               'q': query, 'from': start, 'to': end, 'sort': order, 'show': page_size},
                currencies_by_account={i: a['currency'] for i, a in accounts.items()}, breakdown=breakdown,
                monthly_total=monthly_total, monthly_count=monthly_count, records=filtered[offset:offset + page_size],
                filtered_total=sum((Decimal(r['amount']) for _, r in filtered), Decimal(0)),
                budgets=[b for b in budgets.values() if b['month'] == month] if currency == 'SGD' else [])
