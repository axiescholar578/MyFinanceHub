"""Pure, cash-inclusive performance metrics. Keep fractions unrounded until display."""
from decimal import Decimal, DecimalException, localcontext


def _roots(terms):
    """Distinct positive daily discount roots up to 1, including tangent roots.

    Divide the sparse NPV polynomial by x**pivot before differentiating.
    This preserves positive roots and removes one sign change per recursion.
    Critical points separate monotone intervals of the rescaled polynomial.
    """
    first = terms[0][1] > 0
    change = next((i for i, (_, c) in enumerate(terms) if (c > 0) != first), None)
    if change is None:
        return []
    pivot = terms[change - 1][0]
    derivative = [(d, c * (d - pivot)) for d, c in terms if d != pivot]
    cuts = _roots(derivative)
    start = terms[0][0]

    def value(x):
        return sum(c * x ** (d - start) for d, c in terms)

    roots = []
    lo, left = Decimal(0), terms[0][1]
    for hi in sorted(set(cuts + [Decimal(1)])):
        right = value(hi)
        if hi != 1 and abs(right) <= sum(abs(c) * hi ** (d - start)
                                         for d, c in terms) * Decimal("1e-36"):
            right = Decimal(0)
        if not right:
            roots.append(hi)
        elif left and (left > 0) != (right > 0):
            a, b = lo, hi
            for _ in range(150):
                mid = (a + b) / 2
                if (value(mid) > 0) == (left > 0):
                    a = mid
                else:
                    b = mid
            roots.append((a + b) / 2)
        lo, left = hi, right
    return roots


def xirr(flows):
    """Annual money-weighted return, ACT/365. Investor contributions are negative."""
    with localcontext() as ctx:
        ctx.prec = 50
        by_day = {}
        for day, amount in flows:
            if day is None or amount is None or not Decimal(amount).is_finite():
                return None, "Missing dated cash flow or valuation."
            by_day[day] = by_day.get(day, Decimal(0)) + amount
        days = sorted(day for day in by_day if by_day[day])
        if len(days) < 2:
            return None, "Need nonzero net flows on two distinct dates."
        terms = [((day - days[0]).days, by_day[day]) for day in days]
        changes = sum((a > 0) != (b > 0) for (_, a), (_, b) in zip(terms, terms[1:]))
        if changes > 12:
            return None, "Too many flow sign changes to exclude multiple roots."
        try:
            roots = _roots(terms)
            # Reverse time to isolate discount factors > 1 without overflow.
            reverse = [(terms[-1][0] - d, c) for d, c in reversed(terms)]
            roots.extend(1 / x for x in _roots(reverse) if x != 1)
            if not roots:
                return None, "No XIRR root above -100%."
            if len(roots) > 1:
                return None, "Multiple XIRR roots. No unique annual return."
            result = roots[0] ** -365 - 1
            if result <= -1 or result.adjusted() > 18:
                return None, "Annual return outside supported precision."
            return result, "Annualized using actual elapsed days and a 365-day year."
        except DecimalException:
            return None, "Annual return outside supported precision."


def twr(rows):
    """Link close-to-close returns after removing each closing external flow."""
    rows = list(rows)
    if len(rows) < 2:
        return None, "Need opening and closing valuations."
    previous = rows[0][0]
    factor = Decimal(1)
    for closing, flow in rows[1:]:
        if any(v is None or not Decimal(v).is_finite() for v in (previous, closing, flow)):
            return None, "Missing valuation or external flow."
        if previous <= 0:
            return None, "Each interval needs a positive opening value."
        if closing - flow < 0:
            return None, "Negative pre-flow value prevents meaningful linking."
        factor *= Decimal(closing - flow) / previous
        previous = closing
    return factor - 1, "Cumulative return with external flows at end of day."
