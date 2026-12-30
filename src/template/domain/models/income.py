"""Domain models for income tracking."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal, Optional

from pydantic import Field

from ..schema_model import CamelCaseModel


class RecurringIncome(CamelCaseModel):
    """Editable salary / income template that generates monthly snapshots."""

    id: Optional[int] = None
    owner_member_id: int
    personal_group_id: int
    label: str = Field(..., min_length=1, max_length=255)
    amount: float = Field(..., gt=0)
    currency: str = "ARS"
    active: bool = True
    start_year: Optional[int] = None
    start_month: Optional[int] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class IncomeInstance(CamelCaseModel):
    """Per-month income entry — either a recurring snapshot or a one-off variable income."""

    id: Optional[int] = None
    personal_group_id: int
    owner_member_id: int
    year: int
    month: int
    source: Literal["recurring", "variable"]
    income_date: Optional[date] = None
    recurring_income_id: Optional[int] = None
    label: str = Field(..., min_length=1, max_length=255)
    amount: float = Field(..., gt=0)
    currency: str = "ARS"
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class RecurringPersonalExpense(CamelCaseModel):
    """Template for a recurring personal expense (e.g. rent, subscriptions)."""

    id: Optional[int] = None
    personal_group_id: int
    owner_member_id: int
    label: str = Field(..., min_length=1, max_length=255)
    amount: float = Field(..., gt=0)
    currency: str = "ARS"
    category_name: str = Field(..., min_length=1, max_length=50)
    active: bool = True
    start_year: Optional[int] = None
    start_month: Optional[int] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class RecurringPersonalExpenseInstance(CamelCaseModel):
    """Per-month snapshot of a recurring personal expense."""

    id: Optional[int] = None
    personal_group_id: int
    recurring_expense_id: int
    year: int
    month: int
    label: str = Field(..., min_length=1, max_length=255)
    amount: float = Field(..., gt=0)
    currency: str = "ARS"
    category_name: str = Field(..., min_length=1, max_length=50)
    created_at: Optional[datetime] = None
