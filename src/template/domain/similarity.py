"""When two amounts are close enough to be the same purchase or income typed twice."""

from template.domain.models.enums import PaymentType

# Same name (or description): room for rounding, tips or a slightly different total.
SAME_NAME_MARGIN = 0.05
# Only the day matches: tighter, or unrelated purchases of a similar price would warn all the time.
SAME_DAY_MARGIN = 0.01

_CENT_ROUNDING = 0.005


def amount_gap(a: float, b: float) -> float:
    """Absolute difference between two amounts."""
    return abs(a - b)


def is_close_amount(a: float, b: float, margin: float) -> bool:
    """Whether the amounts differ by at most `margin`, as a fraction of the larger one."""
    return amount_gap(a, b) <= max(abs(a), abs(b)) * margin + _CENT_ROUNDING


def purchase_total(amount: float, installments: int, payment_type: PaymentType) -> float:
    """The whole purchase: a credit row's own amount is just one installment."""
    return amount * installments if payment_type == PaymentType.CREDIT else amount
