"""Search for one member — expenses, personal fixed expenses and incomes — across every group
they are in, or one of them."""

import logging
from datetime import date
from typing import Optional

from template.adapters.repositories import GroupRepository, SearchRepository
from template.domain.models.group import Group, GroupType
from template.domain.models.member import Member
from template.domain.models.split import EqualSplit, ExactAmountsSplit, PercentageSplit
from template.domain.schemas.search import ExpenseSearchResponse, ExpenseSearchResult
from template.service_layer.search_query import MOVEMENT_CATEGORIES, parse_query

MAX_RESULTS = 50

logger = logging.getLogger(__name__)


class NotAMemberError(Exception):
    """The member asked to search a group they do not belong to."""


class SearchService:
    def __init__(self, groups: GroupRepository, search: SearchRepository):
        self._groups = groups
        self._search = search

    def search(self, member: Member, q: str, group_id: Optional[int] = None) -> ExpenseSearchResponse:
        """Search `q` across every group the member is in, or just `group_id` when given."""
        query = parse_query(q)
        if query is None:
            return ExpenseSearchResponse(results=[], has_more=False)

        group_ids = self._resolve_group_ids(member, group_id)
        purchase_limit = MAX_RESULTS + 1

        expense_results = self._search_expenses(member, group_ids, query, purchase_limit)
        personal = self._personal_in_scope(member, group_ids)
        fixed_results = self._search_fixed(member, personal, query, purchase_limit)
        income_results = self._search_incomes(member, personal, query, purchase_limit)

        purchases = self._group_into_purchases(expense_results, fixed_results, income_results)
        purchases.sort(key=self._purchase_sort_key, reverse=True)
        has_more = len(purchases) > MAX_RESULTS

        results = [row for purchase in purchases[:MAX_RESULTS] for row in purchase]
        results.sort(key=self._sort_key, reverse=True)
        return ExpenseSearchResponse(results=results, has_more=has_more)

    def _resolve_group_ids(self, member: Member, group_id: Optional[int]) -> list[int]:
        """Groups to search: just `group_id` (validated) when given, else every group `member` is in."""
        if group_id is None:
            return self._groups.list_ids_for_member_all(member.id)

        personal = self._groups.get_personal_for_owner(member.id)
        is_own_personal = personal is not None and personal.id == group_id
        if not is_own_personal:
            if self._groups.get(group_id) is None or not self._groups.is_member(group_id, member.id):
                raise NotAMemberError()
        return [group_id]

    def _search_expenses(
        self, member: Member, group_ids: list[int], query, purchase_limit: int
    ) -> list[ExpenseSearchResult]:
        """Expense rows across `group_ids`, each carrying `yourShare` for `member`."""
        members_by_group: dict[int, dict[int, Member]] = {}
        results = []
        for expense, share, group, payer in self._search.search_expenses(group_ids, query, purchase_limit):
            if group.id not in members_by_group:
                members_by_group[group.id] = {m.id: m for m in self._groups.list_members(group.id)}
            results.append(self._from_expense(expense, share, group, payer, member, members_by_group[group.id]))
        return results

    def _personal_in_scope(self, member: Member, group_ids: list[int]) -> Optional[Group]:
        """`member`'s own personal group when the search covers it, else None. Fixed expenses and
        incomes live only there, so this is what keeps another member's from ever showing up."""
        personal = self._groups.get_personal_for_owner(member.id)
        if personal is None or personal.id not in group_ids:
            return None
        return personal

    def _search_fixed(
        self, member: Member, personal: Optional[Group], query, purchase_limit: int
    ) -> list[ExpenseSearchResult]:
        """Personal fixed-expense months, only when `member`'s own personal group is in scope."""
        if personal is None:
            return []
        fixed = self._search.search_personal_fixed(personal.id, member.name, query, purchase_limit)
        return [self._from_fixed(row, personal.id, personal.name, member) for row in fixed]

    def _search_incomes(
        self, member: Member, personal: Optional[Group], query, purchase_limit: int
    ) -> list[ExpenseSearchResult]:
        """Income months, only when `member`'s own personal group is in scope."""
        if personal is None:
            return []
        incomes = self._search.search_incomes(personal.id, member.name, query, purchase_limit)
        return [self._from_income(row, personal.id, personal.name, member) for row in incomes]

    @staticmethod
    def _group_into_purchases(
        expense_results: list[ExpenseSearchResult],
        fixed_results: list[ExpenseSearchResult],
        income_results: list[ExpenseSearchResult],
    ) -> list[list[ExpenseSearchResult]]:
        """Group rows into purchases, mirroring the repository's cap keys: expense installments
        share `parentExpenseId`, and every month of one recurring template (group recurring
        expense, personal fixed expense or recurring income) is a single purchase. Each kind keys
        its own namespace: the templates live in different tables, so their ids can repeat."""
        by_key: dict[tuple, list[ExpenseSearchResult]] = {}
        for result in expense_results:
            if result.recurring_template_id is not None:
                key: tuple = ("recurring", result.recurring_template_id)
            else:
                key = ("expense", result.parent_expense_id)
            by_key.setdefault(key, []).append(result)
        for result in fixed_results:
            by_key.setdefault(("recurring_personal", result.recurring_template_id), []).append(result)
        for result in income_results:
            if result.recurring_template_id is not None:
                key = ("recurring_income", result.recurring_template_id)
            else:
                key = ("income", result.id)
            by_key.setdefault(key, []).append(result)
        return list(by_key.values())

    @classmethod
    def _purchase_sort_key(cls, purchase: list[ExpenseSearchResult]) -> tuple:
        """Latest occurrence first (cuotas share their purchase date, so for credit this is the
        purchase date; a recurring template ranks by its most recent month)."""
        rows_key = [cls._sort_key(r) for r in purchase]
        return (max(d for d, _ in rows_key), max(i for _, i in rows_key))

    @staticmethod
    def _sort_key(result: ExpenseSearchResult) -> tuple:
        day = result.date or date(result.period_year, result.period_month, 1)
        return (day, result.id)

    @staticmethod
    def _deserialize_split_strategy(data: dict):
        """Convert the raw split_strategy JSON column back into a domain SplitStrategy."""
        if data["type"] == "equal":
            return EqualSplit(participant_ids=data.get("participant_ids"))
        if data["type"] == "percentage":
            return PercentageSplit(data["percentages"])
        if data["type"] == "exact":
            return ExactAmountsSplit(data["amounts"])
        raise ValueError(f"Unknown split strategy type: {data['type']}")

    @classmethod
    def _your_share(cls, expense, searcher: Member, group_members: dict[int, Member]) -> Optional[float]:
        """`searcher`'s part of `expense`, or None when today's membership cannot split it
        (e.g. an equal split whose participants have all left the group)."""
        try:
            strategy = cls._deserialize_split_strategy(expense.split_strategy)
            shares = strategy.calculate_shares(expense.amount, list(group_members.values()))
        except ValueError:
            logger.warning("Cannot compute yourShare for expense %s", expense.id, exc_info=True)
            return None
        return shares.get(searcher.id, 0.0)

    @staticmethod
    def _receiver_name(expense, group_members: dict[int, Member]) -> Optional[str]:
        """Who got the money of a loan or a settle payment, as their split tells it."""
        if expense.category not in MOVEMENT_CATEGORIES:
            return None
        parts = expense.split_strategy.get("amounts") or expense.split_strategy.get("percentages") or {}
        receivers = [int(id_) for id_, part in parts.items() if part > 0 and int(id_) != expense.payer_id]
        return ", ".join(group_members[id_].name for id_ in receivers if id_ in group_members) or None

    @classmethod
    def _from_expense(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        cls, expense, share, group, payer, searcher: Member, group_members: dict[int, Member]
    ) -> ExpenseSearchResult:
        is_personal = group.group_type == GroupType.PERSONAL.value
        return ExpenseSearchResult(
            kind="expense",
            id=expense.id,
            parent_expense_id=expense.parent_expense_id or expense.id,
            description=expense.description,
            amount=expense.amount,
            currency=expense.currency or "ARS",
            your_share=None if is_personal else cls._your_share(expense, searcher, group_members),
            date=expense.date,
            category=expense.category,
            group_id=group.id,
            group_name=group.name,
            group_type=group.group_type,
            payer_id=payer.id,
            payer_name=payer.name,
            receiver_name=cls._receiver_name(expense, group_members),
            installment_no=expense.installment_no or 1,
            installments=expense.installments or 1,
            period_year=share.year,
            period_month=share.month,
            period_settled=None if is_personal else bool(share.is_settled),
            recurring_template_id=expense.recurring_template_id,
        )

    @staticmethod
    def _from_fixed(row, group_id: int, group_name: str, owner: Member) -> ExpenseSearchResult:
        return ExpenseSearchResult(
            kind="recurring_personal",
            id=row.id,
            parent_expense_id=None,
            description=row.label,
            amount=row.amount,
            currency=row.currency or "ARS",
            your_share=None,
            date=None,
            category=row.category_name,
            group_id=group_id,
            group_name=group_name,
            group_type=GroupType.PERSONAL.value,
            payer_id=owner.id,
            payer_name=owner.name,
            installment_no=1,
            installments=1,
            period_year=row.year,
            period_month=row.month,
            period_settled=None,
            recurring_template_id=row.recurring_expense_id,
        )

    @staticmethod
    def _from_income(row, group_id: int, group_name: str, owner: Member) -> ExpenseSearchResult:
        return ExpenseSearchResult(
            kind="income",
            id=row.id,
            parent_expense_id=None,
            description=row.label,
            amount=row.amount,
            currency=row.currency or "ARS",
            your_share=None,
            date=None,
            category="",
            group_id=group_id,
            group_name=group_name,
            group_type=GroupType.PERSONAL.value,
            payer_id=owner.id,
            payer_name=owner.name,
            installment_no=1,
            installments=1,
            period_year=row.year,
            period_month=row.month,
            period_settled=None,
            recurring_template_id=row.recurring_income_id,
        )
