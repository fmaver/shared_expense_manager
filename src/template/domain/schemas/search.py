"""Search and unsettled-month response schemas."""

from datetime import date
from typing import Literal, Optional

from template.domain.schema_model import CamelCaseModel


class UnsettledMonth(CamelCaseModel):
    """A past month of a group that was left unsettled."""

    year: int
    month: int


class ExpenseSearchResult(CamelCaseModel):
    """One expense row (one installment), one personal fixed-expense month, or one income month
    (`income_instances`: a recurring snapshot or a one-off) that matched."""

    kind: Literal["expense", "recurring_personal", "income"]
    id: int
    parent_expense_id: Optional[int]
    description: str
    amount: float
    currency: str
    your_share: Optional[float]
    date: Optional[date]
    category: str
    group_id: int
    group_name: str
    group_type: str
    payer_id: Optional[int]
    payer_name: str
    # Who got the money, in a loan or a settle payment; None for everything else.
    receiver_name: Optional[str] = None
    installment_no: int
    installments: int
    period_year: int
    period_month: int
    period_settled: Optional[bool]
    # Template a recurring row was materialized from (group recurring expense, personal fixed
    # expense or recurring income); rows sharing it (and `kind`) are one recurring "purchase".
    # None for everything else.
    recurring_template_id: Optional[int] = None


class ExpenseSearchResponse(CamelCaseModel):
    results: list[ExpenseSearchResult]
    has_more: bool
