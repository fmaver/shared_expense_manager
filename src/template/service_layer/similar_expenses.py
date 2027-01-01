"""Possible duplicates of a new expense across every group its author belongs to.

The same purchase can be typed twice in different places: once in a shared group and again in the
personal one. The comparison itself is the repository's; here it is decided where to look.
"""

from datetime import date
from typing import Optional

from template.adapters.repositories import GroupRepository
from template.domain.models.category import Category
from template.domain.models.group import GroupType
from template.domain.models.member import Member
from template.domain.models.models import Expense
from template.domain.models.repository import ExpenseRepository
from template.domain.schemas.expense import SimilarExpenseResponse
from template.domain.similarity import amount_gap, purchase_total
from template.service_layer.expense_service import expense_to_response


def _involves(expense: Expense, member_id: int, members: list[Member]) -> bool:
    """Whether the member paid it or has a part in it."""
    if expense.payer_id == member_id:
        return True
    try:
        shares = expense.split_strategy.calculate_shares(expense.amount, members)
    except ValueError:
        return False
    return shares.get(member_id, 0.0) > 0


def find_similar_across_groups(  # pylint: disable=too-many-arguments,too-many-positional-arguments,too-many-locals
    expenses: ExpenseRepository,
    groups: GroupRepository,
    member_id: int,
    amount: float,
    description: str,
    expense_date: date,
    currency: str = "ARS",
    target_group_id: Optional[int] = None,
) -> list[SimilarExpenseResponse]:
    """Look in every group of the member, archived and personal included.

    `target_group_id` is where the new expense is going, if known: its matches come first and are
    not filtered. In the other groups only what involves the member counts (a purchase between
    other people is not theirs typed twice), and money moving between members never does.
    """
    found: list[SimilarExpenseResponse] = []
    for group_id in groups.list_ids_for_member_all(member_id):
        matches = expenses.find_similar_expenses(
            group_id=group_id,
            year=expense_date.year,
            month=expense_date.month,
            amount=amount,
            description=description,
            expense_date=expense_date,
            currency=currency,
        )
        if matches and group_id != target_group_id:
            members = groups.list_members(group_id)
            matches = [
                e
                for e in matches
                if not Category.is_internal_category(e.category.name) and _involves(e, member_id, members)
            ]
        group = groups.get(group_id) if matches else None
        if group is None:
            continue
        found.extend(
            SimilarExpenseResponse(
                **expense_to_response(e).model_dump(by_alias=False),
                group_id=group_id,
                group_name=group.name,
                is_personal=group.group_type == GroupType.PERSONAL,
            )
            for e in matches
        )
    return sorted(
        found,
        key=lambda e: (
            e.group_id != target_group_id,
            amount_gap(purchase_total(e.amount, e.installments, e.payment_type), amount),
        ),
    )
