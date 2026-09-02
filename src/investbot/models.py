"""Domain models. Money is Decimal everywhere.

These are the neutral shapes every connector produces. The pydantic field
aliases are Schwab wire names -- the one permitted wire-format detail
outside brokers/schwab/, because they are how the Schwab parser constructs
the models (see brokers/schwab/parse.py). Another connector maps its own
names onto the field names, not the aliases.
"""
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from .redact import redact_account


class Instrument(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    symbol: str
    asset_type: str = Field(alias="assetType")
    cusip: str | None = None
    description: str | None = None
    #: Schwab's finer classification, e.g. EXCHANGE_TRADED_FUND under
    #: assetType COLLECTIVE_INVESTMENT.
    instrument_type: str | None = Field(default=None, alias="type")


class Position(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    instrument: Instrument
    long_quantity: Decimal = Field(Decimal("0"), alias="longQuantity")
    short_quantity: Decimal = Field(Decimal("0"), alias="shortQuantity")
    average_price: Decimal = Field(Decimal("0"), alias="averagePrice")
    market_value: Decimal = Field(Decimal("0"), alias="marketValue")
    current_day_profit_loss: Decimal = Field(Decimal("0"), alias="currentDayProfitLoss")
    long_open_profit_loss: Decimal = Field(Decimal("0"), alias="longOpenProfitLoss")

    @property
    def symbol(self) -> str:
        return self.instrument.symbol

    @property
    def quantity(self) -> Decimal:
        """Net signed quantity: negative when net short."""
        return self.long_quantity - self.short_quantity

    @property
    def cost_basis(self) -> Decimal | None:
        """None for bonds, whose wire units do not reconcile.

        Schwab reports fixed-income `quantity` in $1,000 units but
        `averagePrice` per $100 of face, so the obvious product is short by
        roughly 10x -- it read a ~$105,000 note as ~$10,500 of basis. The
        factor is not exactly 10 either, because premium bonds amortize.
        Authoritative basis comes from the positions export instead.
        """
        if self.instrument.asset_type == "FIXED_INCOME":
            return None
        return self.average_price * self.quantity

    @property
    def unrealized_pl(self) -> Decimal | None:
        basis = self.cost_basis
        return None if basis is None else self.market_value - basis


class Balances(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    cash_balance: Decimal = Field(Decimal("0"), alias="cashBalance")
    liquidation_value: Decimal = Field(Decimal("0"), alias="liquidationValue")
    buying_power: Decimal = Field(Decimal("0"), alias="buyingPower")
    equity: Decimal = Field(Decimal("0"), alias="equity")
    long_market_value: Decimal = Field(Decimal("0"), alias="longMarketValue")


class Account(BaseModel):
    model_config = ConfigDict(extra="ignore")

    account_number: str
    account_type: str
    balances: Balances
    positions: list[Position] = []

    @property
    def display_number(self) -> str:
        return redact_account(self.account_number)


class AccountRef(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    account_number: str = Field(alias="accountNumber")
    hash_value: str = Field(alias="hashValue")

    @property
    def display_number(self) -> str:
        """Always use this for output. The raw field is for API calls only."""
        return redact_account(self.account_number)

    @property
    def display_hash(self) -> str:
        return redact_account(self.hash_value)


class Quote(BaseModel):
    model_config = ConfigDict(extra="ignore")

    symbol: str
    last_price: Decimal = Decimal("0")
    bid_price: Decimal = Decimal("0")
    ask_price: Decimal = Decimal("0")
    net_change: Decimal = Decimal("0")
    net_percent_change: Decimal = Decimal("0")
    total_volume: int = 0
