"""Adapters from Schwab's browser exports into ledger rows.

Schwab's CSV export formats. Another connector needs its own; there is no
live-API equivalent for lot-level basis at any broker, so these stay
Schwab-shaped and nothing generic consumes them. The ledger rows they
produce are neutral.

Every adapter refuses what it does not recognise. A silently mis-parsed
cost basis produces a wrong tax return, which is strictly worse than an
import that fails and says why.

Nothing here estimates. When the available history cannot account for a
position's full share count, the lots it yields are marked `unknown` and
`tlh.py` will not act on them.
"""
import csv
import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from ...errors import ParseError
from ...ledger import (
    ACQUIRING_ACTIONS,
    PositionBasis,
    RealizedLot,
    CONFIDENCE_EXACT,
    CONFIDENCE_UNKNOWN,
    GRANULARITY_LOT,
    GRANULARITY_POSITION,
    Lot,
    TransactionRow,
)

TRANSACTION_COLUMNS = (
    "Date", "Action", "Symbol", "Description",
    "Quantity", "Price", "Fees & Comm", "Amount",
)

#: Actions that remove shares. Schwab's sign convention is inconsistent --
#: "Sell" reports a positive quantity while "Full Redemption" reports a
#: negative one -- so direction comes from the action, never the sign.
DISPOSING_ACTIONS = frozenset({"Sell", "Full Redemption"})

#: Share counts reconcile to four decimals in Schwab's own reporting.
_QUANTITY_TOLERANCE = Decimal("0.0001")

#: Schwab masks account numbers as XXX794 in filenames and ...794 inside
#: file contents. Requiring three mask characters keeps ordinary digit runs
#: -- export timestamps, especially -- from reading as account fragments.
_MASKED_ACCOUNT = re.compile(r"[X\*.]{3,}(\d{3,})")


def _parse_date(raw: str) -> date:
    """Schwab prints "posted as of traded". The wash-sale clock and the
    holding-period clock both run on the trade date, so the second date
    wins whenever both are present."""
    text = raw.split(" as of ")[-1].strip()
    try:
        return datetime.strptime(text, "%m/%d/%Y").date()
    except ValueError as exc:
        raise ParseError(f"unparseable transaction date {raw!r}") from exc


def _parse_money(raw: str | None) -> Decimal | None:
    """None means the field was blank. Zero would claim Schwab reported a
    zero, which is a different fact."""
    if raw is None:
        return None
    text = raw.replace("$", "").replace(",", "").strip()
    if not text:
        return None
    try:
        return Decimal(text)
    except InvalidOperation as exc:
        raise ParseError(f"unparseable money value {raw!r}") from exc


def infer_account(filename: str, known: set[str] | frozenset[str]) -> str:
    """Resolve a masked filename fragment against known last-4s.

    Schwab masks the download name to the last three digits, which is not
    enough on its own. Matching it against the accounts investbot can see
    recovers the last-4 -- or refuses, rather than picking one.
    """
    # Searched as raw text: this also takes a title line, which may itself
    # contain slashes (a date), so basename-ing it would cut the mask off.
    match = _MASKED_ACCOUNT.search(filename)
    if not match:
        raise ParseError(f"no masked account fragment in filename {filename!r}")
    fragment = match.group(1)
    candidates = sorted(a for a in known if a.endswith(fragment))
    if not candidates:
        raise ParseError(f"no account ends with {fragment!r}")
    if len(candidates) > 1:
        raise ParseError(
            f"ambiguous account fragment {fragment!r}: matches {candidates}"
        )
    return candidates[0]


def infer_account_from_file(
    path: Path | str, known: set[str] | frozenset[str]
) -> str:
    """Resolve the account from the filename, falling back to the title line.

    Some exports carry the mask only in the filename, others only in their
    first line. Neither is guaranteed, so both are tried before giving up.
    """
    path = Path(path)
    try:
        return infer_account(path.name, known)
    except ParseError:
        pass
    with path.open(newline="") as fh:
        first = fh.readline()
    return infer_account(first, known)


def _find_header(rows: list[list[str]]) -> int:
    """Skip any preamble Schwab prints above the header."""
    for index, row in enumerate(rows):
        if row and row[0].strip() == "Date":
            return index
    raise ParseError("no header row found; expected a row beginning with 'Date'")


def parse_transactions_csv(path: Path | str, *, account: str) -> list[TransactionRow]:
    with Path(path).open(newline="") as fh:
        rows = list(csv.reader(fh))

    start = _find_header(rows)
    header = [c.strip() for c in rows[start]]
    missing = [c for c in TRANSACTION_COLUMNS if c not in header]
    unexpected = [c for c in header if c and c not in TRANSACTION_COLUMNS]
    if missing or unexpected:
        raise ParseError(
            "unexpected transaction export column layout; "
            f"missing={missing} unexpected={unexpected}"
        )

    index = {name: header.index(name) for name in TRANSACTION_COLUMNS}
    parsed: list[TransactionRow] = []
    for row in rows[start + 1:]:
        if not row or not any(cell.strip() for cell in row):
            continue
        get = lambda name: row[index[name]] if index[name] < len(row) else ""  # noqa: E731
        parsed.append(
            TransactionRow(
                account=account,
                trade_date=_parse_date(get("Date")),
                action=get("Action").strip(),
                symbol=get("Symbol").strip(),
                description=get("Description").strip(),
                quantity=_parse_money(get("Quantity")),
                price=_parse_money(get("Price")),
                fees=_parse_money(get("Fees & Comm")),
                amount=_parse_money(get("Amount")),
            )
        )
    return parsed


def derive_lots(
    rows: list[TransactionRow],
    *,
    symbol: str,
    live_quantity: Decimal,
    account: str,
) -> list[Lot]:
    """Reconstruct open lots for one symbol, FIFO, from transaction history.

    The confidence gate is the whole point: derived lots are promoted to
    `exact` only when the reconstructed share count agrees with the share
    count Schwab currently reports. Agreement means the history accounts
    for every share held, so the basis is verified rather than assumed.
    Disagreement means shares were acquired outside the file, and any
    basis derived from it would be confidently wrong.
    """
    relevant = sorted(
        (r for r in rows if r.symbol == symbol),
        key=lambda r: r.trade_date,
    )
    open_lots: list[list] = []
    incomplete = False

    for row in relevant:
        if row.action in ACQUIRING_ACTIONS:
            quantity = abs(row.quantity) if row.quantity is not None else None
            if not quantity or row.price is None:
                # An acquisition whose size or price is missing leaves a
                # hole the reconstruction cannot see past.
                incomplete = True
                continue
            open_lots.append([quantity, row.price, row.trade_date])
        elif row.action in DISPOSING_ACTIONS:
            remaining = abs(row.quantity) if row.quantity is not None else Decimal("0")
            while remaining > 0 and open_lots:
                taken = min(remaining, open_lots[0][0])
                open_lots[0][0] -= taken
                remaining -= taken
                if open_lots[0][0] <= 0:
                    open_lots.pop(0)
            if remaining > 0:
                # Sold more than the history explains: the earlier lots are
                # simply not in this file.
                incomplete = True

    if not open_lots:
        return []

    derived_total = sum(lot[0] for lot in open_lots)
    reconciles = abs(derived_total - live_quantity) <= _QUANTITY_TOLERANCE
    confidence = (
        CONFIDENCE_EXACT if reconciles and not incomplete else CONFIDENCE_UNKNOWN
    )
    return [
        Lot(
            account=account,
            symbol=symbol,
            open_date=opened,
            quantity=quantity,
            cost_per_share=price,
            confidence=confidence,
            source="transactions",
        )
        for quantity, price, opened in open_lots
    ]


POSITION_COLUMNS = (
    "Symbol", "Description", "Price", "Qty (Quantity)",
    "Mkt Val (Market Value)", "Cost Basis", "Reinvest?", "Asset Type",
)

#: Footer rows Schwab appends to the positions export. None is a holding.
_POSITION_SUMMARY_ROWS = frozenset({
    "Positions Total", "Cash & Cash Investments", "Futures Cash",
    "Futures Positions Market Value", "Account Total",
})

REALIZED_COLUMNS = (
    "Symbol", "Closed Date", "Opened Date", "Quantity", "Proceeds",
    "Cost Basis (CB)", "Gain/Loss ($)", "Term", "Wash Sale?", "Disallowed Loss",
)

#: IRC 1211(b): net capital losses offset ordinary income up to this much
#: per year. The excess carries forward indefinitely.
ANNUAL_CAPITAL_LOSS_DEDUCTION = Decimal("3000")


def loss_target_for(realized: Decimal) -> Decimal:
    """How much *more* loss is worth realising, given what is already banked.

    The goal is a net capital loss equal to the annual ordinary-income
    allowance: every gain offset, and no more loss than the year can use.
    Loss beyond that only carries forward, while the sale has already
    emptied a sleeve.

    Returns a negative number, or zero once the allowance is used up.
    """
    return min(-ANNUAL_CAPITAL_LOSS_DEDUCTION - realized, Decimal("0"))


@dataclass(frozen=True)
class RealizedSummary:
    long_term: Decimal
    short_term: Decimal

    @property
    def net(self) -> Decimal:
        return self.long_term + self.short_term

    @property
    def deductible_this_year(self) -> Decimal:
        """Only a net *loss* is deductible, and only up to the annual cap."""
        if self.net >= 0:
            return Decimal("0")
        return min(-self.net, ANNUAL_CAPITAL_LOSS_DEDUCTION)

    @property
    def carryforward(self) -> Decimal:
        if self.net >= 0:
            return Decimal("0")
        return max(-self.net - ANNUAL_CAPITAL_LOSS_DEDUCTION, Decimal("0"))


def _header_row(rows: list[list[str]], first: str, columns: tuple) -> int:
    for index, row in enumerate(rows):
        if row and row[0].strip() == first:
            return index
    raise ParseError(f"no header row found; expected a row beginning with {first!r}")


def _validate(header: list[str], columns: tuple, what: str) -> dict:
    missing = [c for c in columns if c not in header]
    if missing:
        raise ParseError(
            f"unexpected {what} export column layout; missing={missing}"
        )
    return {name: header.index(name) for name in columns}


def parse_positions_csv(path: Path | str) -> list[PositionBasis]:
    """Position-level basis and reinvestment status from the positions export."""
    with Path(path).open(newline="") as fh:
        rows = list(csv.reader(fh))

    start = _header_row(rows, "Symbol", POSITION_COLUMNS)
    header = [c.strip() for c in rows[start]]
    index = _validate(header, POSITION_COLUMNS, "positions")

    parsed: list[PositionBasis] = []
    for row in rows[start + 1:]:
        if not row or not row[0].strip():
            continue
        symbol = row[0].strip()
        if symbol in _POSITION_SUMMARY_ROWS:
            continue
        get = lambda n: row[index[n]] if index[n] < len(row) else ""  # noqa: E731
        quantity = _parse_money(get("Qty (Quantity)"))
        basis = _parse_money(get("Cost Basis"))
        value = _parse_money(get("Mkt Val (Market Value)"))
        if quantity is None or basis is None or value is None:
            continue
        parsed.append(
            PositionBasis(
                symbol=symbol,
                quantity=quantity,
                cost_basis=basis,
                market_value=value,
                reinvesting=get("Reinvest?").strip().lower() == "yes",
                asset_type=get("Asset Type").strip(),
            )
        )
    return parsed


def position_lots(
    rows: list[PositionBasis],
    *,
    account: str,
    covered: dict[str, Decimal] | None = None,
) -> list[Lot]:
    """Turn position-level basis into lots the analyzer can consume.

    Marked `position` granularity so downstream code knows it may propose a
    whole-position sale and nothing finer.

    `covered` maps symbols to the share count already backed by verified
    lot-level basis. A positions export restates the entire holding, so
    emitting a position record for a symbol whose lots are already known
    would double its share count. Partial coverage does not count -- the
    uncovered shares still need basis from somewhere.
    """
    covered = covered or {}
    return [
        Lot(
            account=account,
            symbol=row.symbol,
            open_date=None,
            quantity=row.quantity,
            cost_per_share=row.cost_basis / row.quantity,
            confidence=CONFIDENCE_EXACT,
            source="positions_export",
            granularity=GRANULARITY_POSITION,
        )
        for row in rows
        if row.quantity > 0 and covered.get(row.symbol) != row.quantity
    ]


def parse_realized_csv(path: Path | str) -> list[RealizedLot]:
    """Closed lots from the realized gain/loss export."""
    with Path(path).open(newline="") as fh:
        rows = list(csv.reader(fh))

    start = _header_row(rows, "Symbol", REALIZED_COLUMNS)
    header = [c.strip() for c in rows[start]]
    index = _validate(header, REALIZED_COLUMNS, "realized gain/loss")

    parsed: list[RealizedLot] = []
    for row in rows[start + 1:]:
        if not row or not row[0].strip():
            continue
        get = lambda n: row[index[n]] if index[n] < len(row) else ""  # noqa: E731
        gain = _parse_money(get("Gain/Loss ($)"))
        if gain is None:
            continue
        opened = get("Opened Date").strip()
        parsed.append(
            RealizedLot(
                symbol=row[0].strip(),
                closed_date=_parse_date(get("Closed Date")),
                opened_date=_parse_date(opened) if opened else None,
                quantity=_parse_money(get("Quantity")) or Decimal("0"),
                proceeds=_parse_money(get("Proceeds")) or Decimal("0"),
                cost_basis=_parse_money(get("Cost Basis (CB)")) or Decimal("0"),
                gain_loss=gain,
                term="long" if get("Term").strip() == "Long Term" else "short",
                wash_sale=get("Wash Sale?").strip().lower() == "yes",
                disallowed=_parse_money(get("Disallowed Loss")),
            )
        )
    return parsed


def realized_summary(rows: list[RealizedLot]) -> RealizedSummary:
    return RealizedSummary(
        long_term=sum((r.gain_loss for r in rows if r.term == "long"), Decimal("0")),
        short_term=sum((r.gain_loss for r in rows if r.term == "short"), Decimal("0")),
    )


LOT_DETAIL_COLUMNS = (
    "Open Date", "Quantity", "Cost/Share", "Market Value", "Cost Basis",
    "Gain/Loss ($)", "Holding Period",
)

#: The lot-detail export carries no Symbol column. The ticker appears only
#: in the title line, e.g. "XLK Lot Details for  ...794 as of ...".
_LOT_TITLE = re.compile(r"^([A-Z0-9.]+)\s+Lot Details\b")


def parse_lot_details_csv(
    path: Path | str, *, account: str, symbol: str | None = None
) -> list[Lot]:
    """Lot-level basis for one holding, exported one position at a time.

    The symbol is read from the title line because the export has no column
    for it. An unreadable title raises rather than falling back to the
    filename: attributing a lot to the wrong ticker corrupts the basis of
    two holdings at once, and does so silently.
    """
    with Path(path).open(newline="") as fh:
        rows = list(csv.reader(fh))

    if symbol is None:
        title = rows[0][0] if rows and rows[0] else ""
        match = _LOT_TITLE.match(title.strip())
        if not match:
            raise ParseError(
                f"cannot read a symbol from the lot-details title {title!r}; "
                "pass --symbol explicitly"
            )
        symbol = match.group(1)

    start = _header_row(rows, "Open Date", LOT_DETAIL_COLUMNS)
    header = [c.strip() for c in rows[start]]
    index = _validate(header, LOT_DETAIL_COLUMNS, "lot details")

    lots: list[Lot] = []
    for row in rows[start + 1:]:
        if not row or not row[0].strip() or row[0].strip() == "Total":
            continue
        get = lambda n: row[index[n]] if index[n] < len(row) else ""  # noqa: E731
        quantity = _parse_money(get("Quantity"))
        cost = _parse_money(get("Cost/Share"))
        if quantity is None or cost is None or quantity <= 0:
            continue
        lots.append(
            Lot(
                account=account,
                symbol=symbol,
                open_date=_parse_date(get("Open Date")),
                quantity=quantity,
                cost_per_share=cost,
                confidence=CONFIDENCE_EXACT,
                source="lot_export",
                granularity=GRANULARITY_LOT,
            )
        )
    return lots
