"""Read-only review of an owner-scoped main export and its reviewed evidence."""
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext


TABLES = ("accounts", "assets", "holdings", "transactions", "income", "expenses",
          "transfers", "conversions", "prices", "fx")
CURRENCIES = {"SGD", "USD", "HKD", "MYR"}
CASH_KINDS = {"income": "INCOME", "expenses": "EXPENSE", "transfers": "TRANSFER", "conversions": "CONVERSION"}
POSITION_KINDS = {"BUY", "SELL", "DIVIDEND", "INTEREST", "DEPOSIT", "WITHDRAWAL"}
BROKERAGE_TYPES = {"brokerage", "investment", "broker", "trading"}
ZERO = Decimal(0)
CENT = Decimal("0.01")


def iso_day(value):
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            result = date.fromisoformat(value)
            if value == result.isoformat():
                return result
        except ValueError:
            pass
    return None


def positive_id(value):
    if isinstance(value, str) and value.isascii() and value.isdecimal() and len(value) <= 19:
        value = int(value)
    if type(value) is int and 0 < value < 2**63:
        return value
    return None


def amount(value):
    if not isinstance(value, (str, int, Decimal)) or isinstance(value, bool):
        return None
    try:
        result = Decimal(value)
    except InvalidOperation:
        return None
    if (not result.is_finite() or result.copy_abs() > Decimal("1e24")
            or result.as_tuple().exponent < -10):
        return None
    return result


def words(value):
    return value.strip() if isinstance(value, str) else ""


@dataclass(eq=False)
class Record:
    table: str
    row: dict
    key: int | None


def review_export(export, owner_id):
    """Review fictional rows scoped to one verified owner. No source object is changed."""
    with localcontext() as context:
        context.prec = 80
        return ExportReview(export, owner_id).run()


class ExportReview:
    def __init__(self, export, owner_id):
        self.export = export if isinstance(export, dict) else {}
        self.owner_id = str(owner_id) if owner_id else ""
        self.issues = []
        self.invalid = set()
        self.reported = set()
        self.records = defaultdict(list)
        self.accounts = {}
        self.assets = {}
        self.positions = {}
        self.events = []
        self.prices = {}
        self.fx = {}
        self.account_records = {}
        self.position_records = {}
        self.account_closes = {}
        self.position_closes = {}
        self.bad_cash = defaultdict(list)
        self.bad_positions = defaultdict(list)
        self.unknown_cash = []
        self.unknown_positions = []
        self.invalid_section = False
        self.start = self.end = None

    def flag(self, record, code, message, correction, *, original=None, proposed=None):
        key = (record, code, message)
        if key in self.reported:
            return
        self.reported.add(key)
        if record is not None:
            self.invalid.add(record)
        self.issues.append(dict(
            code=code, record_type=record.table if record else "export",
            record_id=record.row.get("id") if record and record.key else None,
            message=message, correction=correction, blocking=True, original=original, proposed=proposed,
        ))

    def collect(self):
        if not self.owner_id:
            self.flag(None, "missing_owner", "The review has no verified owner.",
                      "Select a verified fixture owner before reviewing an export.")
            return
        for table in TABLES:
            groups = defaultdict(list)
            rows = self.export.get(table, ())
            if not isinstance(rows, (list, tuple)):
                self.flag(None, "invalid_record", f"The {table} export section is not a list of records.",
                          "Provide the source rows as a list of named records.")
                self.invalid_section = True
                continue
            for row in rows:
                if not isinstance(row, dict):
                    record = Record(table, {}, None)
                    self.records[table].append(record)
                    self.flag(record, "invalid_record", f"An entry in {table} is not a record.",
                              "Provide the source export as named fields with stable record identifiers.")
                    self.uncertain(record)
                    continue
                owner = row.get("user_id")
                if owner and str(owner) != self.owner_id:
                    continue
                record = Record(table, row, positive_id(row.get("id")))
                self.records[table].append(record)
                # Keep valid IDs attached to missing-owner findings, but never trust their payload.
                if not owner:
                    self.flag(record, "missing_owner", "The source row has no ownership reference.",
                              "Verify and record the source owner ID before including this row.")
                    self.uncertain(record)
                elif record.key is None:
                    self.flag(record, "missing_identifier", "The source row has no valid stable identifier.",
                              "Recover its positive source ID from the original export.")
                    self.uncertain(record)
                else:
                    groups[record.key].append(record)
            for group in groups.values():
                if len(group) > 1:
                    code = "duplicate_transaction" if table in (*CASH_KINDS, "transactions") else "duplicate_record"
                    for record in group:
                        self.flag(record, code, "Several source rows share this stable identifier.",
                                  "Compare their original references and keep only the verified distinct facts.")
                        self.uncertain(record)

    def uncertain(self, record):
        row = record.row
        day = iso_day(row.get("date", row.get("opened_on")))
        if record.table == "accounts":
            self.unknown_cash.append(day)
        elif record.table == "holdings":
            self.unknown_positions.append(day)
        elif record.table in (*CASH_KINDS, "transactions"):
            accounts = [positive_id(row.get("account_id"))]
            if record.table in ("transfers", "conversions"):
                accounts.append(positive_id(row.get("target_id")))
            for key in accounts:
                if key and row.get("user_id"):
                    self.bad_cash[key].append(day)
                else:
                    self.unknown_cash.append(day)
            if record.table == "transactions":
                key = positive_id(row.get("holding_id"))
                if key and row.get("user_id"):
                    self.bad_positions[key].append(day)
                else:
                    self.unknown_positions.append(day)

    def coverage(self):
        evidence = self.export.get("coverage") or {}
        if not isinstance(evidence, dict):
            evidence = {}
        self.start = iso_day(evidence.get("from_day"))
        self.end = iso_day(evidence.get("through_day"))
        source = words(evidence.get("evidence"))
        if not self.start or not self.end or self.start > self.end or not source:
            self.flag(None, "missing_coverage", "The export has no verified opening-to-closing coverage.",
                      "Supply a reviewed opening date, closing date and source statement or evidence reference.")
            self.start = self.end = None
            return None
        if self.end > date.today():
            self.flag(None, "invalid_coverage_date", "The reviewed closing date is in the future.",
                      "Use the most recent closed statement and its verified date.")
            self.start = self.end = None
            return None
        return self.start, self.end, source

    def collect_accounts(self):
        for record in self.records["accounts"]:
            if record in self.invalid:
                continue
            row = record.row
            day, opening = iso_day(row.get("opened_on")), amount(row.get("opening_cash"))
            name, kind = words(row.get("account_name")), words(row.get("account_type"))
            code, evidence = words(row.get("base_currency")), words(row.get("evidence"))
            self.account_records[record.key] = record
            self.account_closes[record.key] = amount(row.get("closing_cash"))
            if not day or opening is None or not evidence:
                self.flag(record, "missing_opening_balance", "Dated opening cash or its evidence is missing.",
                          "Supply the cash opening date and confirmed amount, including an explicit zero when applicable.")
            if self.end and day and day > self.end:
                self.flag(record, "invalid_opening_date", "The account opened after the reviewed close.",
                          "Verify the account opening date and the statement period.")
            if code not in CURRENCIES:
                self.flag(record, "currency_inconsistency", "The account has no supported currency.",
                          "Confirm the account statement currency before mapping any cash postings.")
            if not name or not kind:
                self.flag(record, "invalid_account", "The account name or type is missing.",
                          "Supply the account label and account type from reviewed evidence.")
            if record not in self.invalid:
                self.accounts[record.key] = dict(id=record.key, name=name, account_type=kind, currency=code,
                                                 opened_on=day, opening_cash=opening, evidence=evidence)
            else:
                self.bad_cash[record.key].append(day)

    def collect_assets(self):
        for record in self.records["assets"]:
            if record in self.invalid:
                continue
            row = record.row
            if words(row.get("currency")) not in CURRENCIES:
                self.flag(record, "currency_inconsistency", "The asset has no supported quote currency.",
                          "Verify the listing or asset currency against its original identifier.")
            if not words(row.get("ticker")) or not words(row.get("asset_class")):
                self.flag(record, "unresolved_asset", "The asset has no verified ticker or asset class.",
                          "Review the source instrument identifier, ticker and asset class.")
            if record not in self.invalid:
                self.assets[record.key] = row

    def collect_positions(self):
        for record in self.records["holdings"]:
            if record in self.invalid:
                continue
            row = record.row
            day, evidence = iso_day(row.get("opened_on")), words(row.get("evidence"))
            account = self.account_link(record, row.get("account_id"))
            asset = self.assets.get(positive_id(row.get("asset_id")))
            if asset is None:
                self.flag(record, "unresolved_asset", "The holding has no verified owner-scoped asset link.",
                          "Review its stable asset ID. A matching ticker cannot establish identity.")
            units = amount(row.get("opening_units"))
            unit_cost, fees = amount(row.get("opening_unit_cost")), amount(row.get("opening_fees"))
            if units is None or units < 0 or not day or not evidence:
                self.flag(record, "missing_opening_holding", "Dated opening units or their source evidence is missing.",
                          "Supply the dated opening position and evidence independently of current quantity.")
            if (unit_cost is None or unit_cost < 0 or fees is None or fees < 0
                    or (units == 0 and (unit_cost != 0 or fees != 0))):
                self.flag(record, "missing_acquisition_cost", "Opening acquisition cost or fees are missing or invalid.",
                          "Supply the statement acquisition cost per unit and fees, including confirmed zero amounts.")
            if day and ((account and day < account["opened_on"]) or (self.end and day > self.end)):
                self.flag(record, "invalid_opening_date", "The holding opens outside its account or review chronology.",
                          "Verify the holding and account opening dates.")
            declared_code = words(row.get("currency"))
            if account and ((asset and account["currency"] != words(asset.get("currency")))
                            or (declared_code and declared_code != account["currency"])):
                self.flag(record, "currency_inconsistency", "The holding currency differs from the linked account.",
                          "Confirm the listing and account currencies before linking the position.")
            self.position_records[record.key] = record
            self.position_closes[record.key] = amount(row.get("quantity")), amount(row.get("closing_basis"))
            if record not in self.invalid:
                self.positions[record.key] = dict(
                    id=record.key, account_id=account["id"], currency=account["currency"],
                    account_opened_on=account["opened_on"], symbol=words(asset["ticker"]),
                    asset_class=words(asset["asset_class"]), opened_on=day,
                    opening_units=units, opening_unit_cost=unit_cost, opening_fees=fees, evidence=evidence,
                )
            else:
                self.bad_positions[record.key].append(day)

    def account_link(self, record, value, target=False):
        account = self.accounts.get(positive_id(value))
        if account is None:
            name = "destination account" if target else "account"
            self.flag(record, "unresolved_account", f"The {name} has no verified owner-scoped link.",
                      "Review the stable account ID and its opening evidence. Do not infer a link from its display name.")
        return account

    def collect_events(self):
        groups = defaultdict(list)
        for table in ("transactions", *CASH_KINDS):
            for record in self.records[table]:
                if record in self.invalid:
                    continue
                row = record.row
                sequence = positive_id(row.get("sequence"))
                key = words(row.get("source_key"))
                if sequence:
                    groups["sequence", sequence].append(record)
                if key:
                    groups["source", key].append(record)
        for group in groups.values():
            if len(group) > 1:
                for record in group:
                    self.flag(record, "duplicate_transaction", "Another transaction shares its source key or posting sequence.",
                              "Compare the original references. Keep the verified posting with its original order.")
                    self.uncertain(record)
        for table in ("transactions", *CASH_KINDS):
            for record in self.records[table]:
                # Examine duplicate rows too, so correctable relationship/date problems still appear.
                if not record.row.get("user_id"):
                    continue
                event = self.event(record)
                if record in self.invalid:
                    self.uncertain(record)
                else:
                    self.events.append((record, event))
        self.events.sort(key=lambda item: (item[1]["day"], item[1]["sequence"]))

    def event(self, record):
        row = record.row
        kind = CASH_KINDS.get(record.table, words(row.get("kind")).upper())
        day = iso_day(row.get("date"))
        sequence, source_key = positive_id(row.get("sequence")), words(row.get("source_key"))
        if not sequence or not source_key:
            self.flag(record, "missing_transaction_identity", "The transaction has no stable source key or posting order.",
                      "Recover its source transaction key and reviewed sequence, including the order of same-day postings.")
        label = words(row.get("label")) or kind.title()
        account = self.account_link(record, row.get("account_id"))
        code = words(row.get("currency"))
        target = position = None
        if record.table == "transactions" and kind not in POSITION_KINDS:
            self.flag(record, "invalid_transaction", "The transaction kind is unsupported.",
                      "Review the brokerage booking type. Cash journal entries require their own source record.")
        if code not in CURRENCIES or (account and code != account["currency"]):
            self.flag(record, "currency_inconsistency", "The posting currency is unsupported or differs from its account.",
                      "Verify the amount and posting currency against the linked account statement.")
        if kind in ("TRANSFER", "CONVERSION"):
            target = self.account_link(record, row.get("target_id"), target=True)
            target_code = words(row.get("target_currency"))
            if account and target and account["id"] == target["id"]:
                self.flag(record, "unresolved_account", "Both legs point to the same account.",
                          "Verify two distinct source and destination accounts.")
            if (target_code not in CURRENCIES or (target and target_code != target["currency"])
                    or (kind == "TRANSFER" and code != target_code) or (kind == "CONVERSION" and code == target_code)):
                self.flag(record, "currency_inconsistency", "The currencies of the two posting legs conflict.",
                          "Verify both statement currencies and distinguish a same-currency transfer from a conversion.")
        if kind in POSITION_KINDS:
            position_key = positive_id(row.get("holding_id"))
            position = self.positions.get(position_key)
            position_record = self.position_records.get(position_key)
            asset_key = positive_id(row.get("asset_id"))
            if (not position or not asset_key or asset_key not in self.assets
                    or asset_key != positive_id(position_record.row.get("asset_id"))
                    or (account and account["id"] != position["account_id"])):
                self.flag(record, "unresolved_asset", "The transaction does not match a verified holding, asset and account.",
                          "Review all three stable source IDs against the original brokerage statement.")
            if account and not (set(account["account_type"].casefold().split()) & BROKERAGE_TYPES):
                self.flag(record, "unresolved_account", "The linked account is not an investment or brokerage account.",
                          "Verify the investment account link and the source account type.")
        if (not day or day > date.today() or (self.end and day > self.end)
                or any(item and day < item["opened_on"] for item in (account, target, position))):
            self.flag(record, "invalid_transaction_date", "The transaction date is invalid or outside the reviewed chronology.",
                      "Use the original ISO posting date on or after the linked opening dates and through the reviewed close.",
                      original=row.get("date"), proposed="Verified posting date in YYYY-MM-DD")
        cash, units, price = (amount(row.get(field, 0)) for field in ("amount", "units", "price"))
        fee = amount(row.get("fee") if kind in ("BUY", "SELL", "CONVERSION") else row.get("fee", 0))
        execution_rate, received = (amount(row.get(field, 0)) for field in ("execution_rate", "received"))
        if kind in ("BUY", "SELL") and (fee is None or fee < 0 or price is None or price <= 0):
            self.flag(record, "missing_acquisition_cost", "The trade has no valid execution price or fee.",
                      "Use the brokerage confirmation to supply executed price and actual fees.")
        trade = kind in ("BUY", "SELL")
        values = (cash, units, price, fee, execution_rate, received)
        amounts_valid = None not in values and all(value >= 0 for value in values)
        if amounts_valid:
            if trade:
                amounts_valid = cash == 0 and units > 0 and price > 0 and (kind != "SELL" or fee <= units * price)
            else:
                amounts_valid = cash > 0 and units == 0 and price == 0
            if kind == "CONVERSION":
                amounts_valid = (amounts_valid and execution_rate > 0 and received > 0
                                 and received == (cash * execution_rate).quantize(CENT, rounding=ROUND_HALF_UP))
            else:
                amounts_valid = (amounts_valid and execution_rate == 0 and received == 0
                                 and (trade or fee == 0))
        if not amounts_valid:
            self.flag(record, "invalid_amount", "Transaction amounts, fees or conversion proceeds do not reconcile.",
                      "Compare the quantity, amount, execution rate, fees and received amount with the original posting.")
        if record in self.invalid:
            return None
        return dict(
            sequence=sequence, source_key=source_key, day=day, kind=kind,
            account_id=account["id"], currency=code, account_opened_on=account["opened_on"],
            target_id=target["id"] if target else None, target_currency=target["currency"] if target else None,
            target_opened_on=target["opened_on"] if target else None,
            position_id=position["id"] if position else None, position_opened_on=position["opened_on"] if position else None,
            cash=cash, units=units, price=price, fee=fee, execution_rate=execution_rate, received=received, label=label,
        )

    def collect_observations(self):
        for table in ("prices", "fx"):
            observations = defaultdict(list)
            for record in self.records[table]:
                if record in self.invalid:
                    continue
                row = record.row
                day, evidence = iso_day(row.get("date")), words(row.get("evidence"))
                if not day or not evidence or (self.end and day > self.end):
                    self.flag(record, "invalid_observation", "The dated observation or its evidence is invalid.",
                              "Supply the correct date through the reviewed close and a verified source reference.")
                if table == "prices":
                    mark = self.position_price(record, day, evidence)
                    if record not in self.invalid:
                        observations[day, mark["position_id"]].append((record, mark))
                else:
                    mark = self.fx_rate(record, day, evidence)
                    if record not in self.invalid:
                        currency = mark["base"] if mark["quote"] == "SGD" else mark["quote"]
                        observations[day, currency].append((record, mark))
            destination = self.prices if table == "prices" else self.fx
            for key, group in observations.items():
                if len(group) == 1:
                    destination[key] = group[0][1]
                else:
                    for record, _ in group:
                        self.flag(record, "duplicate_observation", "Multiple observations describe the same dated price or FX pair.",
                                  "Select the verified observation and resolve inverse or conflicting duplicates.")

    def position_price(self, record, day, evidence):
        row = record.row
        position = self.positions.get(positive_id(row.get("holding_id")))
        code, price = words(row.get("currency")), amount(row.get("price"))
        if position is None:
            self.flag(record, "unresolved_asset", "The quote has no verified holding link.",
                      "Find the owner-scoped holding this dated quote belongs to.")
        elif code != position["currency"]:
            self.flag(record, "currency_inconsistency", "The dated quote is in a different currency from the holding.",
                      f"Provide the same-date listing quote in {position['currency']}.",
                      original=code, proposed=f"{position['currency']} quote from that date")
        if price is None or price < 0 or (day and position and day < position["opened_on"]):
            self.flag(record, "invalid_observation", "The price or its relation to the position opening is invalid.",
                      "Verify the dated listing price and position opening date.")
        if record not in self.invalid:
            return dict(position_id=position["id"], day=day, currency=code, position_opened_on=position["opened_on"],
                        price=price, evidence=evidence)
        return None

    def fx_rate(self, record, day, evidence):
        row = record.row
        base, quote, rate = words(row.get("base")), words(row.get("quote")), amount(row.get("rate"))
        try:
            verified = datetime.fromisoformat(words(row.get("verified_at")))
        except ValueError:
            verified = None
        if base not in CURRENCIES or quote not in CURRENCIES or base == quote or "SGD" not in (base, quote):
            self.flag(record, "currency_inconsistency", "The FX observation has an unsupported or mismatched pair.",
                      "Verify one direct or inverse pair linking the exposure currency to SGD.")
        if not verified or verified.utcoffset() is None or rate is None or rate <= 0:
            self.flag(record, "invalid_observation", "The FX rate or timezone-qualified verification time is missing or invalid.",
                      "Supply a positive dated reference rate and the time when its evidence was verified.")
        if record not in self.invalid:
            return dict(day=day, base=base, quote=quote, rate=rate, evidence=evidence, verified_at=verified)
        return None

    def reference_rate(self, code, day, record):
        if code == "SGD":
            return Decimal(1)
        mark = self.fx.get((day, code))
        if mark is None:
            self.flag(record, "missing_historical_fx", f"No verified {code}/SGD rate is available for {day}.",
                      f"Provide a dated verified {code}/SGD reference rate. A conversion execution rate is separate.")
            return None
        return mark["rate"] if mark["quote"] == "SGD" else 1 / mark["rate"]

    def replay(self, day, *, report_issues=False):
        cash = {}
        holdings = {}
        for key, account in self.accounts.items():
            if account["opened_on"] <= day:
                cash[key] = dict.fromkeys(("income", "expenses", "transfers", "conversions", "trading",
                                           "funding", "distributions", "fees", "trading_fees", "conversion_fees"), ZERO)
                cash[key]["balance"] = account["opening_cash"]
        for key, position in self.positions.items():
            if position["opened_on"] <= day:
                units = position["opening_units"]
                basis = units * position["opening_unit_cost"] + position["opening_fees"]
                holdings[key] = dict(quantity=units, basis=basis, realized=ZERO)
        for record, event in self.events:
            if event["day"] > day:
                break
            kind = event["kind"]
            source = cash[event["account_id"]]
            pos = holdings.get(event["position_id"])
            if kind in ("BUY", "SELL"):
                units, gross, fee = event["units"], event["units"] * event["price"], event["fee"]
                if kind == "BUY":
                    posting = -(gross + fee)
                    pos["quantity"] += units
                    pos["basis"] -= posting
                elif units > pos["quantity"]:
                    if report_issues:
                        self.flag(record, "unreconciled_holding", "This sale exceeds the position available at that posting.",
                                  "Check opening quantities, omitted trades and the original posting order.")
                        self.uncertain(record)
                    continue
                else:
                    released = (pos["basis"] if units == pos["quantity"]
                                else pos["basis"] * units / pos["quantity"])
                    posting = gross - fee
                    pos["basis"] -= released
                    pos["quantity"] -= units
                    pos["realized"] += posting - released
                category = "trading"
                source["fees"] += fee
                source["trading_fees"] += fee
            elif kind in ("TRANSFER", "CONVERSION"):
                category = "transfers" if kind == "TRANSFER" else "conversions"
                posting = -(event["cash"] + event["fee"])
                receipt = event["cash"] if kind == "TRANSFER" else event["received"]
                target = cash[event["target_id"]]
                target[category] += receipt
                target["balance"] += receipt
                source["fees"] += event["fee"]
                source["conversion_fees"] += event["fee"]
            else:
                category = dict(INCOME="income", EXPENSE="expenses", DEPOSIT="funding", WITHDRAWAL="funding",
                                DIVIDEND="distributions", INTEREST="distributions")[kind]
                posting = -event["cash"] if kind in ("EXPENSE", "WITHDRAWAL") else event["cash"]
            source[category] += posting
            source["balance"] += posting
        return cash, holdings

    @staticmethod
    def uncertain_by(dates, day):
        return any(when is None or when <= day for when in dates)

    def valuations(self):
        if not self.start:
            return []
        days = {self.start, self.end} | {event["day"] for _, event in self.events if event["day"] >= self.start}
        days.update(day for day, _ in self.prices if self.start <= day <= self.end)
        days.update(account["opened_on"] for account in self.accounts.values()
                    if self.start <= account["opened_on"] <= self.end)
        days.update(position["opened_on"] for position in self.positions.values()
                    if self.start <= position["opened_on"] <= self.end)
        requested_dates = self.export.get("valuation_dates", ())
        if not isinstance(requested_dates, (list, tuple)):
            requested_dates = (requested_dates,)
        for raw_day in requested_dates:
            day = iso_day(raw_day)
            if day and self.start <= day <= self.end:
                days.add(day)
            else:
                self.flag(None, "invalid_valuation_date", "A requested valuation date is outside the verified period or invalid.",
                          "Supply an ISO date inside the verified review period.")
        # Historical cost and posting translation also need verified rates, even when outside report sampling.
        for key, pos in self.positions.items():
            if pos["opening_units"] and (pos["opening_unit_cost"] or pos["opening_fees"]):
                self.reference_rate(pos["currency"], pos["opened_on"], self.position_records[key])
        for record, event in self.events:
            self.reference_rate(event["currency"], event["day"], record)
            if event["target_currency"]:
                self.reference_rate(event["target_currency"], event["day"], record)
        for key, account in self.accounts.items():
            if account["opening_cash"]:
                self.reference_rate(account["currency"], account["opened_on"], self.account_records[key])

        summaries = []
        for day in sorted(days):
            cash, holdings = self.replay(day)
            cash_total = ZERO
            position_total = ZERO
            inventory_ready = bool(self.accounts) and not self.invalid_section
            cash_ready = inventory_ready and not self.uncertain_by(self.unknown_cash, day)
            positions_ready = inventory_ready and not self.uncertain_by(self.unknown_positions, day)
            cash_ready = cash_ready and not any(self.uncertain_by(dates, day) for dates in self.bad_cash.values())
            positions_ready = positions_ready and not any(self.uncertain_by(dates, day)
                                                          for dates in self.bad_positions.values())
            for key, balances in cash.items():
                value = balances["balance"]
                if value:
                    rate = self.reference_rate(self.accounts[key]["currency"], day, self.account_records[key])
                    if rate is None:
                        cash_ready = False
                    else:
                        cash_total += value * rate
            for key, holding in holdings.items():
                units = holding["quantity"]
                if not units:
                    continue
                position = self.positions[key]
                record = self.position_records[key]
                mark = self.prices.get((day, key))
                if mark is None:
                    self.flag(record, "missing_historical_price", f"No verified {position['currency']} price is available for {day}.",
                              "Supply the exact-date price in the holding currency and its source evidence.")
                rate = self.reference_rate(position["currency"], day, record)
                if mark is None or rate is None:
                    positions_ready = False
                else:
                    position_total += units * mark["price"] * rate
            summaries.append(dict(
                date=day.isoformat(), cash=cash_total if cash_ready else None,
                positions=position_total if positions_ready else None,
                net_worth=cash_total + position_total if cash_ready and positions_ready else None,
            ))
        return summaries

    def close_reports(self):
        if self.end:
            cash, holdings = self.replay(self.end, report_issues=True)
        else:
            cash, holdings = {}, {}
        account_summaries, position_summaries = [], []
        for key, record in self.account_records.items():
            account = self.accounts.get(key)
            balances = cash.get(key, {})
            value = balances.get("balance")
            reported = self.account_closes[key]
            if self.end and self.uncertain_by(self.bad_cash[key] + self.unknown_cash, self.end):
                value = None
            difference = value - reported if value is not None and reported is not None else None
            matched = difference is not None and difference.copy_abs() < CENT / 2
            if not matched:
                self.flag(record, "unreconciled_account", "The closing cash cannot be verified against the statement.",
                          "Review opening cash, transaction links and the closing statement before accepting a difference.")
                self.bad_cash[key].append(self.end)
            account_summaries.append(dict(
                id=key, name=words(record.row.get("account_name")), currency=words(record.row.get("base_currency")),
                opening=account["opening_cash"] if account else None,
                expected_close=value, reported_close=reported, difference=difference,
                status="Reconciled" if matched else "Correction required",
                **{name: balances.get(name) if value is not None else None for name in
                   ("income", "expenses", "transfers", "conversions", "trading", "funding", "distributions",
                    "fees", "trading_fees", "conversion_fees")},
            ))
        for key, record in self.position_records.items():
            pos = self.positions.get(key)
            closing = holdings.get(key, {})
            quantity, basis = closing.get("quantity"), closing.get("basis")
            reported_quantity, reported_basis = self.position_closes[key]
            if self.end and self.uncertain_by(self.bad_positions[key] + self.unknown_positions, self.end):
                quantity = basis = None
            matched = (quantity is not None and quantity == reported_quantity and reported_basis is not None
                       and (basis - reported_basis).copy_abs() < CENT / 2)
            if not matched:
                self.flag(record, "unreconciled_holding", "Closing quantity or weighted acquisition basis cannot be reconciled.",
                          "Compare dated opening holdings, verified trades and the closing quantity and cost statement.")
                self.bad_positions[key].append(self.end)
            mark = self.prices.get((self.end, key))
            unrealized = None
            if quantity == 0:
                unrealized = -basis
            elif quantity is not None and mark is not None:
                unrealized = quantity * mark["price"] - basis
            position_summaries.append(dict(
                id=key, symbol=pos["symbol"] if pos else "", currency=pos["currency"] if pos else "",
                opening_quantity=pos["opening_units"] if pos else None,
                opening_basis=(pos["opening_units"] * pos["opening_unit_cost"] + pos["opening_fees"]) if pos else None,
                quantity=quantity, basis=basis, reported_quantity=reported_quantity, reported_basis=reported_basis,
                realized=closing["realized"] if quantity is not None else None, unrealized=unrealized,
                status="Reconciled" if matched else "Correction required",
            ))
        return account_summaries, position_summaries

    def run(self):
        self.collect()
        coverage = self.coverage()
        self.collect_accounts()
        self.collect_assets()
        self.collect_positions()
        self.collect_events()
        self.collect_observations()
        accounts, positions = self.close_reports()
        valuations = self.valuations()
        total = sum(map(len, self.records.values()))
        if not self.records["accounts"]:
            self.flag(None, "missing_accounts", "The export has no owned account inventory.",
                      "Provide the reviewed account inventory for this owner.")
        batch = None
        if not self.issues:
            batch = dict(accounts=list(self.accounts.values()), positions=list(self.positions.values()),
                         events=[event for _, event in self.events], coverage=coverage)
        return dict(
            status="Ready" if batch is not None else "Blocked",
            total=total, ready=total - len(self.invalid), needs_correction=len(self.invalid),
            issues=self.issues, accounts=accounts, positions=positions, valuations=valuations, batch=batch,
            prices=list(self.prices.values()) if batch else [], fx=list(self.fx.values()) if batch else [],
        )
