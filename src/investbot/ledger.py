"""Persistent tax-lot ledger. The only module that imports sqlite3.

This is the one piece of investbot that keeps state. Everything reachable
from the Schwab API is re-read on demand; tax lots cannot be, because the
API does not expose them. See the subsystem 4 spec for why that exception
is deliberate.

Money is stored as TEXT and parsed back through Decimal. SQLite's REAL is
an IEEE double, so a REAL column would silently reintroduce floats into
money the rest of the codebase is careful to keep exact.
"""
import os
import csv
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .errors import ParseError, StaleLedgerError
from .washsale import Acquisition

#: Overridable so a ledger can live on an encrypted volume, or one
#: checkout can serve several portfolios.
DEFAULT_LEDGER_PATH = Path(os.environ.get("INVESTBOT_LEDGER_PATH", "data/ledger.db"))

CONFIDENCE_EXACT = "exact"
CONFIDENCE_DERIVED = "derived"
CONFIDENCE_UNKNOWN = "unknown"
CONFIDENCES = frozenset({CONFIDENCE_EXACT, CONFIDENCE_DERIVED, CONFIDENCE_UNKNOWN})

#: Lot-level basis supports specific-lot selection and a holding period.
GRANULARITY_LOT = "lot"
#: Position-level basis is exact for a whole-position sale but cannot pick
#: individual lots, and carries no single open date.
GRANULARITY_POSITION = "position"
GRANULARITIES = frozenset({GRANULARITY_LOT, GRANULARITY_POSITION})

#: Actions that add shares. Reinvestments belong here: they are the most
#: common accidental wash-sale trigger precisely because they do not feel
#: like buying.
ACQUIRING_ACTIONS = frozenset({"Buy", "Reinvest Shares"})

_SCHEMA = """
CREATE TABLE IF NOT EXISTS transactions (
    key         TEXT PRIMARY KEY,
    account     TEXT NOT NULL,
    trade_date  TEXT NOT NULL,
    action      TEXT NOT NULL,
    symbol      TEXT NOT NULL,
    description TEXT NOT NULL,
    quantity    TEXT,
    price       TEXT,
    fees        TEXT,
    amount      TEXT,
    external_id TEXT,
    applied     INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS lots (
    key            TEXT PRIMARY KEY,
    account        TEXT NOT NULL,
    symbol         TEXT NOT NULL,
    open_date      TEXT,
    quantity       TEXT NOT NULL,
    cost_per_share TEXT NOT NULL,
    confidence     TEXT NOT NULL,
    source         TEXT NOT NULL,
    granularity    TEXT NOT NULL DEFAULT 'lot'
);
CREATE TABLE IF NOT EXISTS holdings (
    key         TEXT PRIMARY KEY,
    account     TEXT NOT NULL,
    symbol      TEXT NOT NULL,
    quantity    TEXT NOT NULL,
    cost_basis  TEXT NOT NULL,
    market_value TEXT NOT NULL,
    reinvesting INTEGER NOT NULL,
    asset_type  TEXT NOT NULL,
    as_of       TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS realized (
    key         TEXT PRIMARY KEY,
    account     TEXT NOT NULL,
    symbol      TEXT NOT NULL,
    closed_date TEXT NOT NULL,
    opened_date TEXT,
    quantity    TEXT NOT NULL,
    proceeds    TEXT NOT NULL,
    cost_basis  TEXT NOT NULL,
    gain_loss   TEXT NOT NULL,
    term        TEXT NOT NULL,
    wash_sale   INTEGER NOT NULL,
    disallowed  TEXT,
    source      TEXT NOT NULL DEFAULT 'export'
);
CREATE TABLE IF NOT EXISTS placements (
    run_id      TEXT NOT NULL,
    account     TEXT NOT NULL,
    symbol      TEXT NOT NULL,
    side        TEXT NOT NULL,
    shares      INTEGER NOT NULL,
    limit_price TEXT NOT NULL,
    order_id    INTEGER,
    placed_at   TEXT NOT NULL,
    status      TEXT NOT NULL,
    settled_at  TEXT
);
CREATE INDEX IF NOT EXISTS ix_txn_symbol_date ON transactions (symbol, trade_date);
CREATE INDEX IF NOT EXISTS ix_lots_symbol ON lots (symbol);
"""


def _check_account(account: str) -> str:
    """Refuse anything that is not a bare last-4.

    The ledger is a file on disk whose contents get read back into Claude
    transcripts. A full account number reaching it is the leak this repo
    has already had twice.
    """
    if not (len(account) == 4 and account.isdigit()):
        raise ParseError(
            f"account must be a last-4 fragment, got {len(account)} characters"
        )
    return account


def _text(value: Decimal | None) -> str | None:
    return None if value is None else str(value)


def _money(raw: str | None) -> Decimal | None:
    if raw is None:
        return None
    try:
        return Decimal(raw)
    except InvalidOperation as exc:
        raise ParseError(f"ledger holds an unparseable money value: {raw!r}") from exc


@dataclass(frozen=True)
class LotCoverage:
    """Shares of one holding already backed by verified lot-level basis,
    and what they cost. A positions export restates the whole holding, so
    the import needs both to record only the part the lots do not explain."""

    quantity: Decimal
    cost: Decimal


@dataclass(frozen=True)
class TransactionRow:
    account: str
    trade_date: date
    action: str
    symbol: str
    description: str
    quantity: Decimal | None
    price: Decimal | None
    fees: Decimal | None
    amount: Decimal | None
    #: Schwab's own activity id, when the row came from the API. It beats a
    #: hash of the fields: a re-sync of an overlapping window must not
    #: double-count a fill, and Schwab guarantees this is stable.
    external_id: str | None = None

    def natural_key(self, ordinal: int = 0) -> str:
        """Identity for idempotent import.

        Built from the fields Schwab reproduces identically across exports,
        so re-downloading an overlapping range merges instead of doubling.
        The ordinal separates genuinely repeated same-day events.
        """
        if self.external_id:
            return f"{self.account}|{self.external_id}"
        parts = (
            self.account,
            self.trade_date.isoformat(),
            self.action,
            self.symbol,
            _text(self.quantity) or "",
            _text(self.price) or "",
            _text(self.amount) or "",
            str(ordinal),
        )
        return "|".join(parts)


@dataclass(frozen=True)
class PositionBasis:
    """Position-level cost basis from the positions export.

    Exact, and enough to harvest a whole position. Not enough to select
    individual lots, and it carries no open date, so no holding period.
    """

    symbol: str
    quantity: Decimal
    cost_basis: Decimal
    market_value: Decimal
    #: Straight from Schwab's "Reinvest?" column -- the setting itself,
    #: rather than an inference drawn from past distributions.
    reinvesting: bool
    asset_type: str

    @property
    def unrealized(self) -> Decimal:
        return self.market_value - self.cost_basis


@dataclass(frozen=True)
class RealizedLot:
    symbol: str
    closed_date: date
    opened_date: date | None
    quantity: Decimal
    proceeds: Decimal
    cost_basis: Decimal
    gain_loss: Decimal
    term: str
    wash_sale: bool
    disallowed: Decimal | None


@dataclass(frozen=True)
class PlacementRow:
    """One order investbot placed, until the broker's record settles it.

    The broker's own order list is the same-day duplicate check. This is
    the multi-day one: a filled order left in orders.toml would otherwise be
    placed again tomorrow. `status` is "PLACED" until reconciled, then one of
    brokers.protocol.ORDER_STATUSES.
    """

    run_id: str
    account: str
    symbol: str
    side: str
    shares: int
    limit_price: Decimal
    order_id: int | None
    placed_at: datetime
    status: str
    settled_at: datetime | None


@dataclass(frozen=True)
class Lot:
    account: str
    symbol: str
    #: None when basis is known only at position level, which has no single
    #: open date -- and therefore no holding period.
    open_date: date | None
    quantity: Decimal
    cost_per_share: Decimal
    confidence: str
    source: str
    granularity: str = GRANULARITY_LOT

    @property
    def cost_basis(self) -> Decimal:
        return self.quantity * self.cost_per_share

    def natural_key(self) -> str:
        return "|".join(
            (
                self.account,
                self.symbol,
                self.open_date.isoformat() if self.open_date else "-",
                str(self.quantity),
                str(self.cost_per_share),
                self.granularity,
            )
        )


class Ledger:
    def __init__(self, path: Path | str = DEFAULT_LEDGER_PATH):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.path)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(_SCHEMA)
        self._migrate()
        self._conn.commit()

    #: Columns added after the first release. CREATE TABLE IF NOT EXISTS is
    #: a no-op against an existing table, so these must be added explicitly
    #: or every write to them fails on an older ledger.
    _ADDED_COLUMNS = (
        ("realized", "source", "TEXT NOT NULL DEFAULT 'export'"),
        ("lots", "granularity", "TEXT NOT NULL DEFAULT 'lot'"),
        ("transactions", "external_id", "TEXT"),
        ("transactions", "applied", "INTEGER NOT NULL DEFAULT 0"),
        # The placements table arrived whole, but a ledger created between
        # its first sketch and its final shape would otherwise miss columns.
        ("placements", "account", "TEXT NOT NULL DEFAULT ''"),
        ("placements", "symbol", "TEXT NOT NULL DEFAULT ''"),
        ("placements", "side", "TEXT NOT NULL DEFAULT ''"),
        ("placements", "shares", "INTEGER NOT NULL DEFAULT 0"),
        ("placements", "limit_price", "TEXT NOT NULL DEFAULT '0'"),
        ("placements", "order_id", "INTEGER"),
        ("placements", "placed_at", "TEXT NOT NULL DEFAULT ''"),
        ("placements", "status", "TEXT NOT NULL DEFAULT 'PLACED'"),
        ("placements", "settled_at", "TEXT"),
    )

    def _migrate(self) -> None:
        for table, column, spec in self._ADDED_COLUMNS:
            existing = {c["name"] for c in self.describe(table)}
            if column not in existing:
                self._conn.execute(
                    f"ALTER TABLE {table} ADD COLUMN {column} {spec}"
                )
        # Indexes on added columns must follow the ALTERs, so they live here
        # rather than in _SCHEMA.
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS ix_placements_settled ON placements (settled_at)"
        )

    def __enter__(self) -> "Ledger":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        self._conn.close()

    def describe(self, table: str) -> list[dict]:
        rows = self._conn.execute(f"PRAGMA table_info({table})").fetchall()
        return [{"name": r["name"], "type": r["type"]} for r in rows]

    # -- writes ---------------------------------------------------------

    def record_transactions(self, rows: list[TransactionRow]) -> int:
        """Upsert rows, returning how many were genuinely new."""
        keyed, seen = [], {}
        for row in rows:
            _check_account(row.account)
            base = row.natural_key()
            ordinal = seen.get(base, 0)
            seen[base] = ordinal + 1
            keyed.append((row.natural_key(ordinal), row))

        before = self._count("transactions")
        with self._conn:
            self._conn.executemany(
                "INSERT OR IGNORE INTO transactions "
                "(key,account,trade_date,action,symbol,description,"
                " quantity,price,fees,amount,external_id) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                [
                    (
                        key,
                        r.account,
                        r.trade_date.isoformat(),
                        r.action,
                        r.symbol,
                        r.description,
                        _text(r.quantity),
                        _text(r.price),
                        _text(r.fees),
                        _text(r.amount),
                        r.external_id,
                    )
                    for key, r in keyed
                ],
            )
        return self._count("transactions") - before

    def record_lots(self, lots: list[Lot]) -> int:
        # Two lots sharing a key would overwrite one another on insert.
        # Basis disappearing without an error is the failure mode this repo
        # is built to refuse.
        keys = [lot.natural_key() for lot in lots]
        if len(keys) != len(set(keys)):
            duplicated = sorted({k for k in keys if keys.count(k) > 1})
            raise ParseError(
                f"refusing to record lots with identical keys, which would "
                f"silently overwrite basis: {duplicated}"
            )
        for lot in lots:
            _check_account(lot.account)
            if lot.confidence not in CONFIDENCES:
                raise ParseError(
                    f"unknown basis confidence {lot.confidence!r}; "
                    f"expected one of {sorted(CONFIDENCES)}"
                )
        before = self._count("lots")
        with self._conn:
            self._conn.executemany(
                "INSERT OR REPLACE INTO lots VALUES (?,?,?,?,?,?,?,?,?)",
                [
                    (
                        lot.natural_key(),
                        lot.account,
                        lot.symbol,
                        lot.open_date.isoformat() if lot.open_date else None,
                        str(lot.quantity),
                        str(lot.cost_per_share),
                        lot.confidence,
                        lot.source,
                        lot.granularity,
                    )
                    for lot in lots
                ],
            )
        return self._count("lots") - before

    # -- reads ----------------------------------------------------------

    def transactions(
        self, symbol: str | None = None, since: date | None = None
    ) -> list[TransactionRow]:
        sql = "SELECT * FROM transactions WHERE 1=1"
        args: list[str] = []
        if symbol:
            sql += " AND symbol = ?"
            args.append(symbol)
        if since:
            sql += " AND trade_date >= ?"
            args.append(since.isoformat())
        sql += " ORDER BY trade_date, symbol"
        return [self._row(r) for r in self._conn.execute(sql, args)]

    def unapplied_trades(self) -> list[tuple[str, TransactionRow]]:
        """Filled trades whose effect on the lot ledger is not recorded yet,
        oldest first so FIFO consumption happens in the real order."""
        rows = self._conn.execute(
            "SELECT * FROM transactions WHERE applied = 0 "
            "AND action IN ('Buy','Sell') ORDER BY trade_date, key"
        ).fetchall()
        return [(r["key"], self._row(r)) for r in rows]

    def mark_all_applied(self, symbols: set[str] | frozenset[str]) -> None:
        """Checkpoint: everything recorded so far is baked into an import.

        A lot or positions export states the holding as of its own timestamp,
        so every trade already in the ledger is reflected in it. Replaying
        those on top double-counts. Trades that arrive *after* this call are
        genuinely new and do get applied.
        """
        if not symbols:
            return
        marks = ",".join("?" * len(symbols))
        with self._conn:
            self._conn.execute(
                f"UPDATE transactions SET applied = 1 WHERE symbol IN ({marks})",
                tuple(symbols),
            )

    def mark_applied(self, keys: list[str]) -> None:
        if not keys:
            return
        with self._conn:
            self._conn.executemany(
                "UPDATE transactions SET applied = 1 WHERE key = ?",
                [(k,) for k in keys],
            )

    def replace_symbol_lots(
        self, *, account: str, symbol: str, lots: list[Lot]
    ) -> None:
        """Swap every recorded lot for one holding. Used after applying a
        trade, so the ledger holds one coherent picture rather than the old
        lots plus a correction."""
        with self._conn:
            self._conn.execute(
                "DELETE FROM lots WHERE account = ? AND symbol = ?",
                (account, symbol),
            )
        self.record_lots(lots)

    def lot_coverage(self, *, account: str) -> dict[str, LotCoverage]:
        """Shares and cost per symbol backed by verified lot-level basis."""
        rows = self._conn.execute(
            "SELECT symbol, quantity, cost_per_share FROM lots WHERE account = ? "
            "AND granularity = ? AND confidence = ?",
            (account, GRANULARITY_LOT, CONFIDENCE_EXACT),
        )
        totals: dict[str, LotCoverage] = {}
        for r in rows:
            qty = _money(r["quantity"])
            prior = totals.get(r["symbol"], LotCoverage(Decimal("0"), Decimal("0")))
            totals[r["symbol"]] = LotCoverage(
                prior.quantity + qty,
                prior.cost + qty * _money(r["cost_per_share"]),
            )
        return totals

    def drop_lots(self, *, symbol: str, account: str, granularity: str) -> int:
        """Remove superseded basis for one holding.

        Real lot detail replaces the position-level placeholder rather than
        sitting alongside it, so `investbot lots` shows one truth.
        """
        with self._conn:
            cursor = self._conn.execute(
                "DELETE FROM lots WHERE symbol = ? AND account = ? "
                "AND granularity = ?",
                (symbol, account, granularity),
            )
        return cursor.rowcount

    def lots(self, symbol: str | None = None) -> list[Lot]:
        sql = "SELECT * FROM lots"
        args: list[str] = []
        if symbol:
            sql += " WHERE symbol = ?"
            args.append(symbol)
        sql += " ORDER BY symbol, open_date"
        return [
            Lot(
                account=r["account"],
                symbol=r["symbol"],
                open_date=(date.fromisoformat(r["open_date"])
                           if r["open_date"] else None),
                quantity=_money(r["quantity"]),
                cost_per_share=_money(r["cost_per_share"]),
                confidence=r["confidence"],
                source=r["source"],
                granularity=r["granularity"],
            )
            for r in self._conn.execute(sql, args)
        ]

    def acquisitions(
        self, since: date, tax_advantaged: frozenset[str] | set[str] = frozenset()
    ) -> list[Acquisition]:
        """Share-acquiring events, shaped for `washsale.evaluate`."""
        return [
            Acquisition(
                account=row.account,
                symbol=row.symbol,
                date=row.trade_date,
                quantity=row.quantity or Decimal("0"),
                is_tax_advantaged=row.account in tax_advantaged,
                is_reinvestment=row.action == "Reinvest Shares",
            )
            for row in self.transactions(since=since)
            if row.action in ACQUIRING_ACTIONS
        ]

    def record_holdings(
        self, rows: list[PositionBasis], *, account: str, as_of: date
    ) -> int:
        _check_account(account)
        before = self._count("holdings")
        with self._conn:
            self._conn.executemany(
                "INSERT OR REPLACE INTO holdings VALUES (?,?,?,?,?,?,?,?,?)",
                [
                    (
                        f"{account}|{r.symbol}",
                        account,
                        r.symbol,
                        str(r.quantity),
                        str(r.cost_basis),
                        str(r.market_value),
                        int(r.reinvesting),
                        r.asset_type,
                        as_of.isoformat(),
                    )
                    for r in rows
                ],
            )
        return self._count("holdings") - before

    def holdings(self) -> list[PositionBasis]:
        return [
            PositionBasis(
                symbol=r["symbol"],
                quantity=_money(r["quantity"]),
                cost_basis=_money(r["cost_basis"]),
                market_value=_money(r["market_value"]),
                reinvesting=bool(r["reinvesting"]),
                asset_type=r["asset_type"],
            )
            for r in self._conn.execute("SELECT * FROM holdings ORDER BY symbol")
        ]

    def reinvesting_symbols(self) -> frozenset[str]:
        """Symbols Schwab reports as reinvesting distributions.

        The setting itself, rather than an inference from past payouts --
        it is right even for a holding that has not distributed yet.
        """
        rows = self._conn.execute(
            "SELECT symbol FROM holdings WHERE reinvesting = 1"
        )
        return frozenset(r["symbol"] for r in rows)

    def record_realized(
        self, rows: list[RealizedLot], *, account: str, source: str = "export"
    ) -> int:
        _check_account(account)
        before = self._count("realized")
        with self._conn:
            self._conn.executemany(
                "INSERT OR REPLACE INTO realized VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [
                    (
                        "|".join((account, r.symbol, r.closed_date.isoformat(),
                                  r.opened_date.isoformat() if r.opened_date else "-",
                                  str(r.quantity), str(r.gain_loss))),
                        account,
                        r.symbol,
                        r.closed_date.isoformat(),
                        r.opened_date.isoformat() if r.opened_date else None,
                        str(r.quantity),
                        str(r.proceeds),
                        str(r.cost_basis),
                        str(r.gain_loss),
                        r.term,
                        int(r.wash_sale),
                        str(r.disallowed) if r.disallowed is not None else None,
                        source,
                    )
                    for r in rows
                ],
            )
        return self._count("realized") - before

    def drop_computed_realized(self, symbols: set[str]) -> int:
        """Remove FIFO-computed rows for these symbols.

        Schwab's own realized export is authoritative: it knows which lots
        were actually specified at sale, where this module can only assume
        FIFO. An import must therefore supersede anything computed here,
        never sit alongside it.
        """
        if not symbols:
            return 0
        marks = ",".join("?" * len(symbols))
        with self._conn:
            cursor = self._conn.execute(
                f"DELETE FROM realized WHERE source = 'computed' "
                f"AND symbol IN ({marks})",
                tuple(symbols),
            )
        return cursor.rowcount

    def realized(self, since: date | None = None) -> list[RealizedLot]:
        sql = "SELECT * FROM realized"
        args: list[str] = []
        if since:
            sql += " WHERE closed_date >= ?"
            args.append(since.isoformat())
        return [
            RealizedLot(
                symbol=r["symbol"],
                closed_date=date.fromisoformat(r["closed_date"]),
                opened_date=(date.fromisoformat(r["opened_date"])
                             if r["opened_date"] else None),
                quantity=_money(r["quantity"]),
                proceeds=_money(r["proceeds"]),
                cost_basis=_money(r["cost_basis"]),
                gain_loss=_money(r["gain_loss"]),
                term=r["term"],
                wash_sale=bool(r["wash_sale"]),
                disallowed=_money(r["disallowed"]),
            )
            for r in self._conn.execute(sql, args)
        ]

    # -- freshness ------------------------------------------------------

    def positions_as_of(self) -> date | None:
        """The date of the newest positions export, or None if none."""
        raw = self._conn.execute("SELECT MAX(as_of) FROM holdings").fetchone()[0]
        return date.fromisoformat(raw) if raw else None

    def latest_activity(self) -> date | None:
        """The newest share-changing event the ledger knows of: a buy, a
        sell, a reinvestment, or a placement sync has not yet pulled."""
        marks = ",".join("?" * (len(ACQUIRING_ACTIONS) + 1))
        actions = (*sorted(ACQUIRING_ACTIONS), "Sell")
        trade = self._conn.execute(
            f"SELECT MAX(trade_date) FROM transactions WHERE action IN ({marks})",
            actions,
        ).fetchone()[0]
        placed = self._conn.execute("SELECT MAX(placed_at) FROM placements").fetchone()[0]
        dates = [date.fromisoformat(trade)] if trade else []
        if placed:
            dates.append(datetime.fromisoformat(placed).date())
        return max(dates) if dates else None

    def assert_fresh(self) -> None:
        """Raise StaleLedgerError if any known fill postdates the export.

        An export states the holding as of its own day, so a fill on that
        day is already reflected; only a later one makes it stale."""
        latest = self.latest_activity()
        if latest is None:
            return
        as_of = self.positions_as_of()
        if as_of is None or as_of < latest:
            raise StaleLedgerError(as_of, latest)

    # -- placements -----------------------------------------------------

    def record_placement(self, row: PlacementRow) -> None:
        """Remember an order the moment the broker accepted it."""
        _check_account(row.account)
        with self._conn:
            self._conn.execute(
                "INSERT INTO placements (run_id,account,symbol,side,shares,"
                "limit_price,order_id,placed_at,status,settled_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    row.run_id, row.account, row.symbol, row.side, int(row.shares),
                    str(row.limit_price), row.order_id, row.placed_at.isoformat(),
                    row.status,
                    row.settled_at.isoformat() if row.settled_at else None,
                ),
            )

    def placements(self) -> list[PlacementRow]:
        rows = self._conn.execute(
            "SELECT * FROM placements ORDER BY placed_at, rowid"
        ).fetchall()
        return [self._placement(r) for r in rows]

    def unsettled_placements(self) -> list[PlacementRow]:
        """Every placement the broker's record has not yet closed out,
        oldest first."""
        rows = self._conn.execute(
            "SELECT * FROM placements WHERE settled_at IS NULL "
            "ORDER BY placed_at, rowid"
        ).fetchall()
        return [self._placement(r) for r in rows]

    def settle_placement(
        self, order_id: int, *, status: str, settled_at: datetime
    ) -> bool:
        """Close out a placement against the broker's status. False when no
        unsettled placement carries that id."""
        with self._conn:
            cursor = self._conn.execute(
                "UPDATE placements SET status = ?, settled_at = ? "
                "WHERE order_id = ? AND settled_at IS NULL",
                (status, settled_at.isoformat(), order_id),
            )
        return cursor.rowcount > 0

    @staticmethod
    def _placement(r: sqlite3.Row) -> PlacementRow:
        return PlacementRow(
            run_id=r["run_id"],
            account=r["account"],
            symbol=r["symbol"],
            side=r["side"],
            shares=int(r["shares"]),
            limit_price=_money(r["limit_price"]),
            order_id=r["order_id"],
            placed_at=datetime.fromisoformat(r["placed_at"]),
            status=r["status"],
            settled_at=(datetime.fromisoformat(r["settled_at"])
                        if r["settled_at"] else None),
        )

    def export_csv(self, path: Path | str) -> Path:
        """Dump transactions for hand auditing. Tax records deserve to be
        readable without a SQL client."""
        path = Path(path)
        rows = self.transactions()
        with path.open("w", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(
                ["account", "trade_date", "action", "symbol",
                 "description", "quantity", "price", "fees", "amount"]
            )
            for r in rows:
                writer.writerow(
                    [r.account, r.trade_date.isoformat(), r.action, r.symbol,
                     r.description, _text(r.quantity), _text(r.price),
                     _text(r.fees), _text(r.amount)]
                )
        return path

    # -- internals ------------------------------------------------------

    def _count(self, table: str) -> int:
        return self._conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    @staticmethod
    def _row(r: sqlite3.Row) -> TransactionRow:  # noqa: D401
        return TransactionRow(
            account=r["account"],
            trade_date=date.fromisoformat(r["trade_date"]),
            action=r["action"],
            symbol=r["symbol"],
            description=r["description"],
            quantity=_money(r["quantity"]),
            price=_money(r["price"]),
            fees=_money(r["fees"]),
            amount=_money(r["amount"]),
            external_id=r["external_id"] if "external_id" in r.keys() else None,
        )
