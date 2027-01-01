"""Expense schemas."""

from datetime import date
from typing import Dict, List, Optional

from pydantic import Field, model_validator

from template.domain.models.enums import PaymentType
from template.domain.schema_model import CamelCaseModel


class SplitStrategySchema(CamelCaseModel):
    type: str = Field(..., pattern="^(equal|percentage|exact)$")
    percentages: Optional[Dict[int, float]] = None
    participant_ids: Optional[List[int]] = None
    amounts: Optional[Dict[int, float]] = None


class CategorySchema(CamelCaseModel):
    name: str = Field(..., min_length=1)


class CategoryResponse(CamelCaseModel):
    categories: list[str]


class CategoryWithEmojiResponse(CamelCaseModel):
    """Response model for categories with emojis."""

    name: str
    emoji: str


class ExpenseCreate(CamelCaseModel):
    description: str = Field(..., min_length=1, max_length=255)
    amount: float = Field(..., gt=0)
    date: date
    category: CategorySchema
    payer_id: int
    payment_type: PaymentType
    installments: int = Field(default=1, ge=1)
    split_strategy: SplitStrategySchema
    currency: str = "ARS"

    @model_validator(mode="after")
    def validate_exact_amounts_sum(self) -> "ExpenseCreate":
        """Validate that exact-split amounts sum to the expense total."""
        if self.split_strategy.type == "exact":
            if not self.split_strategy.amounts:
                raise ValueError("amounts required for exact split strategy")
            total = sum(self.split_strategy.amounts.values())
            if abs(total - self.amount) > 0.01:
                raise ValueError(f"amounts must sum to {self.amount}, got {total}")
        return self


class ExpenseResponse(CamelCaseModel):
    id: Optional[int] = None
    description: str
    amount: float
    date: date
    category: str
    payer_id: int
    payment_type: PaymentType
    installments: int
    installment_no: int = 1
    split_strategy: SplitStrategySchema
    parent_expense_id: Optional[int] = None
    recurring_template_id: Optional[int] = None
    currency: str = "ARS"


class SimilarExpenseResponse(ExpenseResponse):
    """A possible duplicate of a new expense, and the group it was found in."""

    group_id: Optional[int] = None
    group_name: Optional[str] = None
    is_personal: bool = False


class DebtTransfer(CamelCaseModel):
    from_member_id: int
    to_member_id: int
    amount: float


class MonthlyBalanceResponse(CamelCaseModel):
    year: int
    month: int
    expenses: list[ExpenseResponse]
    balances: Dict[int, float]
    is_settled: bool = False
    transfers: list[DebtTransfer] = []


class ExpenseDraftResponse(CamelCaseModel):
    """An expense read off an image by the LLM — a suggestion, not a saved expense.

    `confidence` is surfaced deliberately so the UI can tell the user when to look twice.
    `amount` is optional because the model sometimes finds a receipt but no total.
    """

    amount: Optional[float] = None
    description: str
    category: str
    date: date
    payment_type: PaymentType
    installments: int = 1
    currency: str = "ARS"
    confidence: str = "low"


class AggregateBalanceResponse(CamelCaseModel):
    """Every expense and one net balance for a whole group, with months collapsed.

    Used by one-time (occasion) groups, which have no notion of "this month". `is_settled` is
    an all-months property: true only when every month holding expenses is settled.
    """

    group_id: int
    expenses: list[ExpenseResponse]
    balances: Dict[int, float]
    is_settled: bool = False
    transfers: list[DebtTransfer] = []


# ---------------------------------------------------------------------------
# Recurring group expense schemas
# ---------------------------------------------------------------------------


class RecurringGroupExpenseCreate(CamelCaseModel):
    description: str = Field(..., min_length=1, max_length=255)
    amount: float = Field(..., gt=0)
    category: str = Field(..., min_length=1, max_length=50)
    payer_id: int
    payment_type: PaymentType
    split_strategy: SplitStrategySchema
    start_year: int = Field(..., ge=2000, le=2100)
    start_month: int = Field(..., ge=1, le=12)
    currency: str = "ARS"


class RecurringGroupExpenseUpdate(CamelCaseModel):
    description: Optional[str] = Field(default=None, min_length=1, max_length=255)
    amount: Optional[float] = Field(default=None, gt=0)
    category: Optional[str] = Field(default=None, min_length=1, max_length=50)
    payer_id: Optional[int] = None
    payment_type: Optional[PaymentType] = None
    split_strategy: Optional[SplitStrategySchema] = None
    start_year: Optional[int] = Field(default=None, ge=2000, le=2100)
    start_month: Optional[int] = Field(default=None, ge=1, le=12)
    active: Optional[bool] = None
    currency: Optional[str] = None


class RecurringGroupExpenseResponse(CamelCaseModel):
    id: int
    group_id: int
    description: str
    amount: float
    category: str
    payer_id: int
    payment_type: PaymentType
    split_strategy: SplitStrategySchema
    start_year: int
    start_month: int
    active: bool
    currency: str = "ARS"


class MonthTrendPoint(CamelCaseModel):
    year: int
    month: int
    total: float
    by_category: Dict[str, float]
    by_payer: Dict[str, float]
