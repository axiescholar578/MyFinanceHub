from datetime import timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import yfinance as yf


class MarketPriceService:

    @staticmethod
    def get_price(ticker):

        stock = yf.Ticker(ticker)

        data = stock.history(period="1d")

        if len(data) == 0:
            return None

        return round(float(data["Close"].iloc[-1]), 2)

    @staticmethod
    def closing_observation(symbol, currency, exchange, now):
        ticker = yf.Ticker(symbol)
        history = ticker.history(period="5d", interval="1d", auto_adjust=False,
                                 actions=False, timeout=7, raise_errors=True)
        metadata = ticker.get_history_metadata()
        valid_exchanges = {"NMS", "NGM", "NCM"} if exchange == "NMS" else {exchange}
        if ((metadata.get("symbol"), metadata.get("currency")) != (symbol, currency)
                or metadata.get("exchangeName") not in valid_exchanges):
            raise ValueError("Provider identity differs from the reviewed symbol.")
        today = now.astimezone(ZoneInfo(metadata["exchangeTimezoneName"])).date()
        for stamp, value in reversed(list(history["Close"].items())):
            observed = stamp.date()
            price = Decimal(str(value))
            if today - timedelta(days=7) <= observed < today and price.is_finite() and price > 0:
                return observed.isoformat(), price
        raise ValueError("No recent completed trading session.")
