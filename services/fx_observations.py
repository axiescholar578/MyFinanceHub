"""Fetch and validate public Frankfurter FX observations."""
from datetime import date
from decimal import Decimal
import json

CURRENCIES = ("USD", "MYR", "HKD", "EUR", "JPY")

def fetch_rates(client, today, currencies=CURRENCIES, *, observation_day=None):
    rows = []
    for currency in currencies:
        url = f"https://api.frankfurter.dev/v2/rate/{currency}/SGD"
        response = client.get(url, params={"date": observation_day.isoformat()}) if observation_day else client.get(url)
        response.raise_for_status()
        data = json.loads(response.content, parse_float=Decimal)
        if (data["base"], data["quote"]) != (currency, "SGD"):
            raise ValueError(f"Unexpected currency pair for {currency}/SGD")
        observed = date.fromisoformat(data["date"])
        if not 0 <= (today - observed).days <= 7:
            raise ValueError(f"Unexpected observation date for {currency}/SGD: {observed}")
        if observation_day and observed != observation_day:
            raise ValueError(f"No exact-date rate for {currency}/SGD")
        value = data["rate"]
        if type(value) not in (Decimal, int) or not Decimal(value).is_finite() or value <= 0:
            raise ValueError(f"Invalid rate for {currency}/SGD")
        rows.append({
            "rate_date": observed.isoformat(),
            "from_currency": currency,
            "to_currency": "SGD",
            "exchange_rate": str(value),
            "remarks": "Frankfurter v2",
        })
    return rows


