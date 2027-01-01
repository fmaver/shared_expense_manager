"""PersonalLedgerService — computes a member's personal financial ledger for a given month."""

import logging
from datetime import date

from template.adapters.repositories import (
    GroupRepository,
    IncomeRepository,
    RecurringGroupExpenseRepository,
    RecurringPersonalExpenseRepository,
)
from template.domain.models.category import Category
from template.domain.models.expense_manager import ExpenseManager
from template.domain.models.group import Group, GroupType
from template.domain.models.income import (
    IncomeInstance,
    RecurringPersonalExpenseInstance,
)
from template.domain.models.models import expense_shares_in_ars
from template.domain.models.repository import ExpenseRepository
from template.domain.models.split import (
    ExactAmountsSplit,
    PercentageSplit,
    SplitStrategy,
)
from template.domain.schemas.expense import ExpenseResponse, SplitStrategySchema
from template.domain.schemas.income import (
    GroupBalanceItem,
    IncomeInstanceResponse,
    MirroredShareItem,
    OutstandingBalanceItem,
    OutstandingMonth,
    PersonalLedgerResponse,
    RecurringPersonalExpenseInstanceResponse,
)
from template.service_layer.group_service import GroupService
from template.service_layer.income_dates import today_in_buenos_aires
from template.service_layer.recurring_group_expense_service import (
    materialize_recurring_group_expenses,
)
from template.service_layer.unsettled_months import BALANCE_EPSILON

logger = logging.getLogger(__name__)


def _strategy_to_schema(strategy: SplitStrategy) -> SplitStrategySchema:
    """Convert a domain SplitStrategy to its schema representation."""
    if isinstance(strategy, PercentageSplit):
        return SplitStrategySchema(type="percentage", percentages=strategy.percentages)
    if isinstance(strategy, ExactAmountsSplit):
        return SplitStrategySchema(type="exact", amounts=strategy.amounts)
    # EqualSplit — with or without participant_ids
    return SplitStrategySchema(
        type="equal",
        participant_ids=getattr(strategy, "participant_ids", None),
    )


class PersonalLedgerService:
    """Computes a member's personal financial ledger for a given month.

    The ledger aggregates:
    - Income instances (recurring snapshots + variable entries) for the month
    - Direct personal expenses logged in the member's personal group
    - Mirrored shares from the member's other (regular) groups
    """

    def __init__(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        self,
        group_service: GroupService,
        group_repo: GroupRepository,
        expense_repo: ExpenseRepository,
        income_repo: IncomeRepository,
        recurring_expense_repo: RecurringPersonalExpenseRepository,
        recurring_group_repo: RecurringGroupExpenseRepository | None = None,
    ):
        self._group_service = group_service
        self._group_repo = group_repo
        self._expense_repo = expense_repo
        self._income_repo = income_repo
        self._recurring_expense_repo = recurring_expense_repo
        self._recurring_group_repo = recurring_group_repo

    def get_ledger(  # pylint: disable=too-many-locals
        self, owner_member_id: int, year: int, month: int
    ) -> PersonalLedgerResponse:
        """Compute the personal financial ledger for owner_member_id for (year, month).

        Steps:
        A. Resolve (get-or-create) the owner's personal group.
        B. Materialize recurring income snapshots for this month.
        C. Load income instances and sum them.
        D. Load direct personal expenses (expenses in the personal group itself).
        E. Compute mirrored shares from the owner's OTHER groups.
        F. Compute balance totals and return PersonalLedgerResponse.
        """
        # Step A: resolve personal group
        personal_group = self._group_service.get_or_create_personal_group(owner_member_id)

        # Step B: materialize recurring income for this month
        self._materialize_recurring_income(personal_group.id, owner_member_id, year, month)
        # Step B2: materialize recurring personal expenses for this month
        self._materialize_recurring_expenses(personal_group.id, owner_member_id, year, month)

        # Step C: load income instances
        # pylint: disable=import-outside-toplevel
        from template.service_layer.currency_service import get_blue_rate

        # pylint: enable=import-outside-toplevel
        usd_rate = get_blue_rate() or 1.0

        income_instances = self._income_repo.list_instances_for_month(personal_group.id, year, month)
        total_income = round(
            sum(i.amount * usd_rate if getattr(i, "currency", "ARS") == "USD" else i.amount for i in income_instances),
            2,
        )
        incomes_response = [self._income_instance_to_response(i) for i in income_instances]

        # Step D: direct personal expenses (expenses logged directly in the personal group)
        personal_share = self._expense_repo.get_monthly_share(year, month, personal_group.id)
        personal_expenses_list: list[ExpenseResponse] = []
        total_personal_expenses = 0.0
        if personal_share:
            for exp in personal_share.expenses:
                # Defensively exclude internal categories (shouldn't exist in personal group, but safe)
                if not Category.is_internal_category(exp.category.name):
                    exp_ars = exp.amount * usd_rate if getattr(exp, "currency", "ARS") == "USD" else exp.amount
                    total_personal_expenses += exp_ars
                    personal_expenses_list.append(
                        ExpenseResponse(
                            id=exp.id,
                            description=exp.description,
                            amount=exp.amount,
                            date=exp.date,
                            category=exp.category.name,
                            payer_id=exp.payer_id,
                            payment_type=exp.payment_type,
                            installments=exp.installments,
                            installment_no=exp.installment_no,
                            split_strategy=_strategy_to_schema(exp.split_strategy),
                            parent_expense_id=exp.parent_expense_id,
                            recurring_template_id=exp.recurring_template_id,
                            currency=exp.currency,
                        )
                    )
        # Load recurring personal expense instances for this month
        recurring_exp_instances = self._recurring_expense_repo.list_instances_for_month(personal_group.id, year, month)
        total_personal_expenses += sum(
            i.amount * usd_rate if getattr(i, "currency", "ARS") == "USD" else i.amount for i in recurring_exp_instances
        )
        recurring_exp_response = [self._recurring_exp_instance_to_response(i) for i in recurring_exp_instances]
        total_personal_expenses = round(total_personal_expenses, 2)

        # Step E: mirrored shares + net group balances from OTHER groups
        mirrored_shares: list[MirroredShareItem] = []
        group_balances: list[GroupBalanceItem] = []
        total_paid_as_payer_unsettled: float = 0.0
        other_groups = self._group_repo.list_for_member(owner_member_id, include_personal=False)
        for source_group in other_groups:
            if self._recurring_group_repo is not None:
                expense_manager = ExpenseManager(self._expense_repo, source_group.id, self._group_repo)
                materialize_recurring_group_expenses(
                    source_group.id,
                    year,
                    month,
                    self._recurring_group_repo,
                    self._expense_repo,  # type: ignore[arg-type]
                    expense_manager,
                )
            source_share = self._expense_repo.get_monthly_share(year, month, source_group.id)
            if not source_share:
                continue

            # The repository derives an open month's balances from its rows, so these already
            # agree with what the group's own screen shows.
            members_list = self._group_repo.list_members(source_group.id)
            members_dict = {m.id: m for m in members_list}

            # Net group balance for this owner: positive = creditor, negative = debtor
            net_balance = round(source_share.balances.get(str(owner_member_id), 0.0), 2)
            group_balances.append(
                GroupBalanceItem(
                    source_group_id=source_group.id,
                    source_group_name=source_group.name,
                    net_balance=net_balance,
                    is_settled=source_share.is_settled,
                )
            )

            if not source_share.expenses:
                continue
            paid, new_shares = self._process_group_expenses(
                source_group.id,
                source_group.name,
                source_share,
                members_dict,
                owner_member_id,
                usd_rate,
            )
            total_paid_as_payer_unsettled += paid
            mirrored_shares.extend(new_shares)

        # Step F: compute balances
        # Gross shares kept for display context in mirrored shares list
        total_shares_pending = round(sum(s.share_amount for s in mirrored_shares if s.status == "pending"), 2)
        total_shares_realized = round(sum(s.share_amount for s in mirrored_shares if s.status == "realized"), 2)
        total_paid_as_payer_unsettled = round(total_paid_as_payer_unsettled, 2)
        # Net group balance across unsettled groups (signed):
        # positive = you'll receive at settlement, negative = you'll pay
        pending_settlements_total = round(sum(gb.net_balance for gb in group_balances if not gb.is_settled), 2)
        # current_balance: actual cash in pocket right now
        #   = income - direct - money already paid upfront as payer (unsettled) - realized group costs
        current_balance = round(
            total_income - total_personal_expenses - total_paid_as_payer_unsettled - total_shares_realized, 2
        )
        # projected_balance: current + what pending settlements will add/subtract
        projected_balance = round(current_balance + pending_settlements_total, 2)
        # realized_balance: position considering only fully settled groups
        realized_balance = round(total_income - total_personal_expenses - total_shares_realized, 2)

        # Step G: what is still owed today, including past months nobody settled
        outstanding = self._outstanding_balances(other_groups, owner_member_id)

        return PersonalLedgerResponse(
            year=year,
            month=month,
            total_income=total_income,
            incomes=incomes_response,
            total_personal_expenses=total_personal_expenses,
            personal_expenses=personal_expenses_list,
            total_shares_pending=total_shares_pending,
            total_shares_realized=total_shares_realized,
            mirrored_shares=mirrored_shares,
            recurring_personal_expenses=recurring_exp_response,
            group_balances=group_balances,
            total_paid_as_payer_unsettled=total_paid_as_payer_unsettled,
            current_balance=current_balance,
            projected_balance=projected_balance,
            realized_balance=realized_balance,
            pending_settlements_total=pending_settlements_total,
            outstanding_balances=outstanding,
            outstanding_total=round(sum(o.net_balance for o in outstanding), 2),
            usd_rate=usd_rate,
        )

    def _outstanding_balances(self, groups: list[Group], member_id: int) -> list[OutstandingBalanceItem]:
        """The member's balance in each group across every month left unsettled.

        Future months of a regular group hold only installments not due yet, so they stay out;
        a one-time group has no months and counts whole.
        """
        today = today_in_buenos_aires()
        items = []
        for group in groups:
            until = None if group.group_type == GroupType.ONE_TIME else (today.year, today.month)
            months = [
                OutstandingMonth(year=share.year, month=share.month, net_balance=net)
                for share in self._expense_repo.get_open_monthly_shares(group.id, until=until)
                if abs(net := round(share.balances.get(str(member_id), 0.0), 2)) > BALANCE_EPSILON
            ]
            if months:
                items.append(
                    OutstandingBalanceItem(
                        source_group_id=group.id,
                        source_group_name=group.name,
                        net_balance=round(sum(m.net_balance for m in months), 2),
                        months=months,
                    )
                )
        return items

    @staticmethod
    def _process_group_expenses(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        source_group_id: int,
        source_group_name: str,
        source_share,  # MonthlyShare domain object
        members_dict: dict,
        owner_member_id: int,
        usd_rate: float = 1.0,
    ) -> tuple[float, list[MirroredShareItem]]:
        """Process expenses in a single group share for one owner.

        Amounts come out in ARS, computed exactly like the group's balances
        (expense_shares_in_ars): split in the expense's own currency, then converted.

        A settled month's USD rows are converted at today's rate too, not the rate it was
        settled at (which is not stored). Its balances are frozen and correct; only these
        display amounts drift with the rate.

        Returns (total_paid_as_payer, list_of_mirrored_share_items).
        """
        paid = 0.0
        shares_out: list[MirroredShareItem] = []
        for expense in source_share.expenses:
            if Category.is_internal_category(expense.category.name):
                continue
            try:
                paid_ars, shares = expense_shares_in_ars(expense, list(members_dict.values()), usd_rate)
            except ValueError as error:
                logger.warning(
                    "Personal ledger: skipping expense %s of group %s %s-%02d, its split does not validate: %s",
                    expense.id,
                    source_group_id,
                    source_share.year,
                    source_share.month,
                    error,
                )
                rate = usd_rate if getattr(expense, "currency", "ARS") == "USD" else 1.0
                paid_ars, shares = round(expense.amount * rate, 2), None
            if not source_share.is_settled and expense.payer_id == owner_member_id:
                paid += paid_ars
            if shares is None:
                continue
            owner_share = shares.get(owner_member_id, 0.0)
            if owner_share < 0.005:
                continue
            payer = members_dict.get(expense.payer_id)
            shares_out.append(
                MirroredShareItem(
                    source_group_id=source_group_id,
                    source_group_name=source_group_name,
                    source_expense_id=expense.id,
                    description=expense.description,
                    category=expense.category.name,
                    date=expense.date,
                    share_amount=round(owner_share, 2),
                    status="realized" if source_share.is_settled else "pending",
                    installment_no=expense.installment_no,
                    installments=expense.installments,
                    # payer_amount: full expense amount if owner paid upfront, else 0
                    payer_amount=round(paid_ars, 2) if expense.payer_id == owner_member_id else 0.0,
                    payer_id=expense.payer_id,
                    payer_name=payer.name if payer else str(expense.payer_id),
                    is_recurring=expense.recurring_template_id is not None,
                )
            )
        return paid, shares_out

    def find_similar_incomes(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        self,
        personal_group_id: int,
        owner_member_id: int,
        income_date: date,
        amount: float,
        label: str,
        currency: str = "ARS",
    ) -> list[IncomeInstance]:
        """Possible duplicates of a new one-off income.

        The month may never have been opened, so its recurring incomes are materialized first.
        """
        self._materialize_recurring_income(personal_group_id, owner_member_id, income_date.year, income_date.month)
        return self._income_repo.find_similar_incomes(personal_group_id, income_date, amount, label, currency)

    def _materialize_recurring_income(
        self, personal_group_id: int, owner_member_id: int, year: int, month: int
    ) -> None:
        """Ensure all active recurring income templates have a snapshot for (group, year, month).

        Idempotent: existing snapshots are never overwritten (forward-only semantics).
        """
        templates = self._income_repo.list_recurring(personal_group_id, active_only=True)
        for template in templates:
            # Respect the template's start month — don't backfill past months
            if template.start_year and template.start_month:
                if (year, month) < (template.start_year, template.start_month):
                    continue
            self._income_repo.upsert_recurring_instance(
                personal_group_id=personal_group_id,
                owner_member_id=owner_member_id,
                year=year,
                month=month,
                recurring_income_id=template.id,
                label=template.label,
                amount=template.amount,
                currency=template.currency,
            )

    def _materialize_recurring_expenses(
        self, personal_group_id: int, owner_member_id: int, year: int, month: int  # pylint: disable=unused-argument
    ) -> None:
        """Ensure all active recurring expense templates have a snapshot for (group, year, month).

        Idempotent: existing snapshots are never overwritten (forward-only semantics).
        """
        templates = self._recurring_expense_repo.list_for_group(personal_group_id, active_only=True)
        for template in templates:
            # Respect the template's start month — don't backfill past months
            if template.start_year and template.start_month:
                if (year, month) < (template.start_year, template.start_month):
                    continue
            self._recurring_expense_repo.upsert_instance(
                personal_group_id=personal_group_id,
                recurring_expense_id=template.id,
                year=year,
                month=month,
                label=template.label,
                amount=template.amount,
                category_name=template.category_name,
                currency=template.currency,
            )

    @staticmethod
    def _income_instance_to_response(instance: IncomeInstance) -> IncomeInstanceResponse:
        return IncomeInstanceResponse(
            id=instance.id,
            personal_group_id=instance.personal_group_id,
            owner_member_id=instance.owner_member_id,
            year=instance.year,
            month=instance.month,
            source=instance.source,
            income_date=instance.income_date,
            recurring_income_id=instance.recurring_income_id,
            label=instance.label,
            amount=instance.amount,
            currency=instance.currency,
        )

    @staticmethod
    def _recurring_exp_instance_to_response(
        instance: RecurringPersonalExpenseInstance,
    ) -> RecurringPersonalExpenseInstanceResponse:
        return RecurringPersonalExpenseInstanceResponse(
            id=instance.id,
            personal_group_id=instance.personal_group_id,
            recurring_expense_id=instance.recurring_expense_id,
            year=instance.year,
            month=instance.month,
            label=instance.label,
            amount=instance.amount,
            currency=instance.currency,
            category_name=instance.category_name,
        )
