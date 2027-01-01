"""Repository implementations."""

# pylint: disable=too-many-lines

import logging
import re
from datetime import date, datetime, timedelta, timezone
from typing import Dict, List, Optional

from sqlalchemy import Float, String, and_, case, cast, exists, func, or_, true
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, aliased

from template.adapters.orm import (
    ChatSessionModel,
    DueDateModel,
    DueDateReminderModel,
    ExpenseDraftModel,
    ExpenseModel,
    GroupJoinLinkModel,
    GroupMembershipModel,
    GroupModel,
    IncomeInstanceModel,
    InvitationModel,
    MemberModel,
    MonthlyShareModel,
    ProcessedMessageModel,
    PushSubscriptionModel,
    RecurringGroupExpenseInstanceModel,
    RecurringGroupExpenseModel,
    RecurringIncomeModel,
    RecurringPersonalExpenseInstanceModel,
    RecurringPersonalExpenseModel,
    ShortcutTokenModel,
)
from template.domain.models.category import Category
from template.domain.models.enums import (
    InvitationChannel,
    InvitationStatus,
    NotificationType,
    PaymentType,
)
from template.domain.models.expense_manager import usd_rate_for
from template.domain.models.group import Group, GroupStatus, GroupType
from template.domain.models.income import (
    IncomeInstance,
    RecurringIncome,
    RecurringPersonalExpense,
    RecurringPersonalExpenseInstance,
)
from template.domain.models.member import Member
from template.domain.models.models import Expense, MonthlyShare
from template.domain.models.repository import ExpenseRepository
from template.domain.models.split import EqualSplit, ExactAmountsSplit, PercentageSplit
from template.domain.phone import normalize_ar_phone
from template.domain.schemas.due_date import (
    DueDateCreate,
    DueDateResponse,
    DueDateUpdate,
)
from template.domain.schemas.expense import (
    RecurringGroupExpenseCreate,
    RecurringGroupExpenseResponse,
    RecurringGroupExpenseUpdate,
    SplitStrategySchema,
)
from template.domain.schemas.member import MemberUpdate
from template.domain.similarity import (
    SAME_DAY_MARGIN,
    SAME_NAME_MARGIN,
    amount_gap,
    is_close_amount,
)
from template.service_layer.search_query import (
    ACCENTS_FROM,
    ACCENTS_TO,
    MOVEMENT_CATEGORIES,
    ParsedQuery,
    movement_categories,
)
from template.service_layer.search_query import normalize as normalize_python

logger = logging.getLogger(__name__)


class MemberRepository:
    """Member repository"""

    def __init__(self, session: Session):
        """Initialize member repository."""
        self.session = session

    def add(self, member: Member) -> Member:
        """Add a member to the repository."""
        db_member = MemberModel(
            id=member.id,
            name=member.name,
            telephone=member.telephone,
            email=member.email,
            notification_preference=member.notification_preference,
        )
        self.session.add(db_member)
        self.session.commit()
        return member

    def get(self, member_id: int) -> Optional[Member]:
        """Get a member by ID."""
        db_member = self.session.query(MemberModel).filter(MemberModel.id == member_id).first()
        return self._to_domain(db_member) if db_member else None

    def get_member_by_email(self, email: str) -> Optional[Member]:
        """Get a member by their email address."""
        db_member = self.session.query(MemberModel).filter(MemberModel.email == email).first()
        return self._to_domain(db_member) if db_member else None

    def get_member_by_phone(self, phone: str) -> Optional[Member]:
        """Get a member by their phone number."""
        db_member = self.session.query(MemberModel).filter(MemberModel.telephone == phone).first()
        if db_member:
            return self._to_domain(db_member)
        return None

    def create_stub(self, name: str, email: Optional[str] = None, telephone: Optional[str] = None) -> Member:
        """Create a stub member with no password.

        Both contacts are optional. A member with neither is a "ghost": someone tracked by
        name inside a group who is not an app user. Nothing is ever sent to them, because
        every notification path guards on the contact field it needs. They can later claim
        an account through the group's join link.
        """
        db_member = MemberModel(
            name=name,
            email=email,
            telephone=telephone,
            hashed_password=None,
            # EMAIL, like every new member. A ghost has no address, so nothing is sent anyway;
            # an invited stub that later claims an account starts out hearing about expenses.
            notification_preference=NotificationType.EMAIL,
        )
        self.session.add(db_member)
        self.session.commit()
        self.session.refresh(db_member)
        return self._to_domain(db_member)

    def claim_stub(self, member_id: int, email: str, password_hash: str) -> Member:
        """Set email and password on a stub member, making them a full account."""
        db_member = self.session.query(MemberModel).filter(MemberModel.id == member_id).first()
        if not db_member:
            raise ValueError(f"Member {member_id} not found")
        if db_member.hashed_password:
            raise ValueError("Member already has a password")
        db_member.email = email
        db_member.hashed_password = password_hash
        self.session.commit()
        self.session.refresh(db_member)
        return self._to_domain(db_member)

    def mark_phone_verified(self, member_id: int) -> Member:
        """Set phone_verified_at to now for the given member."""
        db_member = self.session.query(MemberModel).filter(MemberModel.id == member_id).first()
        if not db_member:
            raise ValueError(f"Member {member_id} not found")
        db_member.phone_verified_at = datetime.now(timezone.utc)
        self.session.commit()
        self.session.refresh(db_member)
        return self._to_domain(db_member)

    def _to_domain(self, db_member: MemberModel) -> Member:
        """Convert ORM model to domain Member."""
        return Member(
            id=db_member.id,
            name=db_member.name,
            telephone=db_member.telephone,
            email=db_member.email,
            hashed_password=db_member.hashed_password,
            phone_verified_at=db_member.phone_verified_at,
            notification_preference=db_member.notification_preference,
            last_wpp_chat_datetime=db_member.last_wpp_chat_datetime,
        )

    def update_last_wpp_chat(self, phone: str) -> Optional[Member]:
        """Update the last WhatsApp chat datetime for a member."""
        db_member = self.session.query(MemberModel).filter(MemberModel.telephone == phone).first()
        if not db_member:
            return None
        db_member.last_wpp_chat_datetime = datetime.now(timezone.utc)
        self.session.commit()
        print("Updated last_wpp_chat_datetime for member:", db_member.last_wpp_chat_datetime)
        return self._to_domain(db_member)

    def get_last_wpp_chat_time(self, member: Member) -> Optional[datetime]:
        """Get the last WhatsApp chat datetime for a member."""
        db_member = self.session.query(MemberModel).filter(MemberModel.id == member.id).first()
        if not db_member:
            return None
        return db_member.last_wpp_chat_datetime

    def list(self) -> List[Member]:
        """List all members."""
        return [self._to_domain(m) for m in self.session.query(MemberModel).all()]

    def _should_update_chat_datetime(
        self, new_datetime: Optional[datetime], current_datetime: Optional[datetime]
    ) -> bool:
        """Check if the last WhatsApp chat datetime should be updated."""
        if not new_datetime:
            return False

        if not new_datetime.tzinfo:
            new_datetime = new_datetime.replace(tzinfo=timezone.utc)

        if not current_datetime:
            return True

        if not current_datetime.tzinfo:
            current_datetime = current_datetime.replace(tzinfo=timezone.utc)

        return new_datetime > current_datetime

    def update(self, member_id: int, update_data: MemberUpdate) -> Optional[Member]:
        """Update a member's information."""
        db_member = self.session.query(MemberModel).filter(MemberModel.id == member_id).first()
        if not db_member:
            return None

        print("Updating member with fields:")
        print(f"\tname: {update_data.name}")
        print(f"\ttelephone: {update_data.telephone}")
        print(f"\temail: {update_data.email}")
        print(f"\tnotification_preference: {update_data.notification_preference}")
        print(f"\tlast_wpp_chat_datetime: {update_data.last_wpp_chat_datetime}")

        # Update only the fields that are provided
        if update_data.name is not None:
            db_member.name = update_data.name
        if update_data.telephone is not None:
            db_member.telephone = normalize_ar_phone(update_data.telephone)
        if update_data.email is not None:
            db_member.email = update_data.email
        if update_data.notification_preference is not None:
            db_member.notification_preference = update_data.notification_preference
        if update_data.last_wpp_chat_datetime is not None:
            if self._should_update_chat_datetime(update_data.last_wpp_chat_datetime, db_member.last_wpp_chat_datetime):
                db_member.last_wpp_chat_datetime = update_data.last_wpp_chat_datetime

        self.session.commit()
        return self._to_domain(db_member)


_INSTALLMENT_SUFFIX_RE = re.compile(r"\s*\(\d+/\d+\)\s*$")


def _strip_installment_suffix(description: str) -> str:
    """Drop the trailing " (n/N)" a credit expense's description gets expanded with."""
    return _INSTALLMENT_SUFFIX_RE.sub("", description)


class SQLAlchemyExpenseRepository(ExpenseRepository):
    """SQLAlchemy implementation of the ExpenseRepository interface."""

    def __init__(self, session: Session):
        """Initialize SQLAlchemy expense repository."""
        self.session = session

    def save_monthly_share(self, monthly_share: MonthlyShare) -> None:
        """Save a monthly share and its expenses to the database."""
        print(f"\nSaving monthly share for {monthly_share.year}-{monthly_share.month}")
        print(f"Current balances: {monthly_share.balances}")

        # Find existing or create new monthly share
        db_monthly_share = (
            self.session.query(MonthlyShareModel)
            .filter(
                MonthlyShareModel.year == monthly_share.year,
                MonthlyShareModel.month == monthly_share.month,
                MonthlyShareModel.group_id == monthly_share.group_id,
            )
            .first()
        )

        if not db_monthly_share:
            db_monthly_share = MonthlyShareModel(
                year=monthly_share.year,
                month=monthly_share.month,
                group_id=monthly_share.group_id,
                balances=monthly_share.balances,
                is_settled=monthly_share.is_settled,
            )
            self.session.add(db_monthly_share)
            self.session.flush()
        else:
            # Update existing monthly share
            db_monthly_share.balances = monthly_share.balances
            db_monthly_share.is_settled = monthly_share.is_settled

        # Save expenses
        for expense in monthly_share.expenses:
            if not expense.id:  # New expense
                self.add(expense, db_monthly_share.id, db_monthly_share.group_id)

        self.session.commit()
        print(f"Saved monthly share with balances: {db_monthly_share.balances}")

    def settle_monthly_share(self, year: int, month: int, group_id: int) -> None:
        """Settle a monthly share by year, month and group."""
        db_monthly_share = (
            self.session.query(MonthlyShareModel)
            .filter(
                MonthlyShareModel.year == year,
                MonthlyShareModel.month == month,
                MonthlyShareModel.group_id == group_id,
            )
            .first()
        )

        if not db_monthly_share:
            raise ValueError(f"Monthly share for {year}-{month} group {group_id} not found.")

        db_monthly_share.is_settled = True
        self.session.commit()

    def unsettle_monthly_share(self, year: int, month: int, group_id: int) -> None:
        """Remove settlement: delete all 'balance' expenses and mark as unsettled."""
        db_monthly_share = (
            self.session.query(MonthlyShareModel)
            .filter(
                MonthlyShareModel.year == year,
                MonthlyShareModel.month == month,
                MonthlyShareModel.group_id == group_id,
            )
            .with_for_update()
            .populate_existing()
            .first()
        )

        if not db_monthly_share:
            raise ValueError(f"Monthly share for {year}-{month} group {group_id} not found.")

        # A settlement committed while we waited for the lock must be seen whole.
        self.session.expire(db_monthly_share, ["expenses"])
        for expense in list(db_monthly_share.expenses):
            if expense.category == "balance":
                self.session.delete(expense)

        db_monthly_share.is_settled = False
        self.session.commit()

    def get_monthly_share(self, year: int, month: int, group_id: int) -> Optional[MonthlyShare]:
        """Get a monthly share by year, month and group from the database."""
        db_monthly_share = (
            self.session.query(MonthlyShareModel)
            .filter(
                MonthlyShareModel.year == year,
                MonthlyShareModel.month == month,
                MonthlyShareModel.group_id == group_id,
            )
            .first()
        )

        if not db_monthly_share:
            return None

        return self._to_domain_monthly_share(db_monthly_share, self._group_members(group_id))

    def has_monthly_share(self, year: int, month: int, group_id: int) -> bool:
        """Whether the month exists — without loading its rows into the session, which a locked
        load right after would otherwise reuse with whatever values they had before the lock."""
        return self.session.query(
            self.session.query(MonthlyShareModel)
            .filter(
                MonthlyShareModel.year == year,
                MonthlyShareModel.month == month,
                MonthlyShareModel.group_id == group_id,
            )
            .exists()
        ).scalar()

    def get_monthly_share_for_update(self, year: int, month: int, group_id: int) -> MonthlyShare:
        """Get-or-create the month's row and hold `SELECT ... FOR UPDATE` on it until commit.

        The insert is ON CONFLICT DO NOTHING, so two requests creating the first expense of a
        month no longer race into the unique constraint: the second waits for the first to
        commit and then just locks the row it made.
        """
        self.session.execute(
            pg_insert(MonthlyShareModel)
            .values(year=year, month=month, group_id=group_id, balances={}, is_settled=False)
            .on_conflict_do_nothing(index_elements=["group_id", "year", "month"])
        )
        db_monthly_share = (
            self.session.query(MonthlyShareModel)
            .filter(
                MonthlyShareModel.year == year,
                MonthlyShareModel.month == month,
                MonthlyShareModel.group_id == group_id,
            )
            .with_for_update()
            .populate_existing()
            .one()
        )
        # Rows committed while we waited for the lock must be seen: reload the collection.
        self.session.expire(db_monthly_share, ["expenses"])
        return self._to_domain_monthly_share(db_monthly_share, self._group_members(group_id))

    def get_all_monthly_shares(self, group_id: int) -> Dict[str, MonthlyShare]:
        """Get all monthly shares for a group from the database."""
        db_monthly_shares = self.session.query(MonthlyShareModel).filter(MonthlyShareModel.group_id == group_id).all()
        members = self._group_members(group_id)

        return {
            f"{share.year}-{share.month:02d}": self._to_domain_monthly_share(share, members)
            for share in db_monthly_shares
        }

    def get_open_monthly_shares(self, group_id: int, until: Optional[tuple[int, int]] = None) -> List[MonthlyShare]:
        """Unsettled months, oldest first, up to and including `until` (year, month) when given."""
        query = self.session.query(MonthlyShareModel).filter(
            MonthlyShareModel.group_id == group_id, MonthlyShareModel.is_settled.is_(False)
        )
        if until is not None:
            year, month = until
            query = query.filter(
                or_(
                    MonthlyShareModel.year < year,
                    and_(MonthlyShareModel.year == year, MonthlyShareModel.month <= month),
                )
            )
        rows = query.order_by(MonthlyShareModel.year, MonthlyShareModel.month).all()
        members = self._group_members(group_id) if rows else {}
        return [self._to_domain_monthly_share(row, members) for row in rows]

    def _group_members(self, group_id: int) -> Dict[int, Member]:
        """The members a group's equal splits divide among, keyed by id."""
        return {member.id: member for member in GroupRepository(self.session).list_members(group_id)}

    def _to_domain_monthly_share(self, db_share: MonthlyShareModel, members: Dict[int, Member]) -> MonthlyShare:
        """Convert database model to domain model.

        An open month's balances are derived from its rows on every load; the stored JSON is
        only trusted once the month is settled, where it is the frozen snapshot (recomputing it
        at today's blue rate would move a closed month). See
        docs/superpowers/specs/2026-10-15-balance-consistency-design.md.
        """
        monthly_share = MonthlyShare(db_share.year, db_share.month, db_share.group_id)
        if db_share.is_settled:
            monthly_share.settle()
        else:
            monthly_share.unsettle()
        # A copy: mutating the ORM's own dict in place is invisible to SQLAlchemy's change
        # tracking for a plain JSON column.
        monthly_share.balances = dict(db_share.balances or {})

        # Convert expenses
        for db_expense in db_share.expenses:
            category = Category()
            category.name = db_expense.category

            split_strategy = self._deserialize_split_strategy(db_expense.split_strategy)

            expense = Expense(
                id=db_expense.id,
                description=db_expense.description,
                amount=db_expense.amount,
                date=db_expense.date,
                category=category,
                payer_id=db_expense.payer_id,
                payment_type=db_expense.payment_type,
                installments=db_expense.installments,
                installment_no=db_expense.installment_no,
                split_strategy=split_strategy,
                parent_expense_id=db_expense.parent_expense_id,
                recurring_template_id=db_expense.recurring_template_id,
                currency=db_expense.currency,
            )
            monthly_share.expenses.append(expense)

        if not monthly_share.is_settled:
            self._derive_balances(monthly_share, members)
        return monthly_share

    @staticmethod
    def _derive_balances(monthly_share: MonthlyShare, members: Dict[int, Member]) -> None:
        """Recompute an open month's balances in ARS from its rows.

        A row whose split no longer validates must not take every screen of the group down:
        on ValueError the stored balances are kept and the failure is logged.
        """
        stored = monthly_share.balances
        try:
            monthly_share.recalculate_balances(members, usd_rate=usd_rate_for(monthly_share.expenses))
        except ValueError as error:
            logger.warning(
                "Monthly share %s %s: could not derive balances (expenses %s), keeping stored ones: %s",
                monthly_share.group_id,
                monthly_share.period_key,
                [e.id for e in monthly_share.expenses],
                error,
            )
            monthly_share.balances = stored

    def _serialize_split_strategy(self, strategy) -> dict:
        """Convert split strategy to JSON-serializable format."""
        if isinstance(strategy, EqualSplit):
            payload: dict = {"type": "equal"}
            if strategy.participant_ids is not None:
                payload["participant_ids"] = strategy.participant_ids
            return payload
        if isinstance(strategy, PercentageSplit):
            return {"type": "percentage", "percentages": strategy.percentages}
        if isinstance(strategy, ExactAmountsSplit):
            return {"type": "exact", "amounts": strategy.amounts}
        raise ValueError(f"Unknown split strategy type: {type(strategy)}")

    def _deserialize_split_strategy(self, data: dict):
        """Convert JSON data back to split strategy object."""
        if data["type"] == "equal":
            return EqualSplit(participant_ids=data.get("participant_ids"))
        if data["type"] == "percentage":
            return PercentageSplit(data["percentages"])
        if data["type"] == "exact":
            return ExactAmountsSplit(data["amounts"])
        raise ValueError(f"Unknown split strategy type: {data['type']}")

    def add(self, expense: Expense, monthly_share_id: int, group_id: int) -> None:
        """Save an expense to the database."""
        print(f"Saving expense: {expense.description} (Amount: {expense.amount}) to monthly share {monthly_share_id}")
        db_expense = ExpenseModel(
            description=expense.description,
            amount=expense.amount,
            date=expense.date,
            category=expense.category.name,
            payer_id=expense.payer_id,
            payment_type=expense.payment_type,
            installments=expense.installments,
            installment_no=expense.installment_no,
            split_strategy=self._serialize_split_strategy(expense.split_strategy),
            monthly_share_id=monthly_share_id,
            group_id=group_id,
            parent_expense_id=expense.parent_expense_id,
            currency=getattr(expense, "currency", "ARS"),
        )
        self.session.add(db_expense)
        # Flush, not commit: save_monthly_share commits the rows and the balances together, and
        # committing here would release the month's lock halfway through.
        self.session.flush()
        expense.id = db_expense.id
        print(f"Successfully saved expense with ID: {expense.id}")

    def get_expense(self, expense_id: int) -> Optional[Expense]:
        """Get an expense by ID from the database."""
        db_expense = self.session.query(ExpenseModel).filter_by(id=expense_id).first()
        if not db_expense:
            return None
        return self._to_domain_expense(db_expense)

    def get_child_expenses(self, parent_expense_id: int) -> List[Expense]:
        """Get all child expenses for a given parent expense ID."""
        db_expenses = self.session.query(ExpenseModel).filter_by(parent_expense_id=parent_expense_id).all()
        return [self._to_domain_expense(db_expense) for db_expense in db_expenses]

    def get_parent_expense(self, expense_id: int) -> Optional[Expense]:
        """Get the parent expense for a given expense ID."""
        # First get the expense to check its parent_expense_id
        db_expense = self.session.query(ExpenseModel).filter_by(id=expense_id).first()
        if not db_expense or not db_expense.parent_expense_id:
            return None

        # Now get the parent expense
        parent_expense = self.session.query(ExpenseModel).filter_by(id=db_expense.parent_expense_id).first()

        return self._to_domain_expense(parent_expense) if parent_expense else None

    def delete_expense(self, expense_id: int) -> None:
        """Delete an expense from the database."""
        print(f"Deleting expense with ID: {expense_id}")
        expense = self.session.query(ExpenseModel).filter_by(id=expense_id).first()
        if expense:
            self.session.delete(expense)
            self.session.commit()
            print(f"Successfully deleted expense with ID: {expense_id}")

    def get_expenses_by_date(self, specific_date: date) -> List[Expense]:
        """Get all expenses for a specific date."""
        db_expenses = self.session.query(ExpenseModel).filter(ExpenseModel.date == specific_date).all()

        return [
            Expense(
                id=db_expense.id,
                description=db_expense.description,
                amount=db_expense.amount,
                date=db_expense.date,
                category=Category(name=db_expense.category),
                payer_id=db_expense.payer_id,
                payment_type=db_expense.payment_type,
                installments=db_expense.installments,
                installment_no=db_expense.installment_no,
                split_strategy=self._deserialize_split_strategy(db_expense.split_strategy),
                currency=db_expense.currency,
            )
            for db_expense in db_expenses
        ]

    def update_expense(self, expense: Expense) -> None:
        """Update an existing expense in the database."""

        # Fetch the existing expense from the database
        db_expense = self.session.query(ExpenseModel).filter(ExpenseModel.id == expense.id).first()
        if not db_expense:
            raise ValueError(f"Expense with ID {expense.id} not found.")
        print(f"Updating expense {db_expense.description} (ID: {db_expense.id}) as {expense.description}")

        # Update the fields of the existing expense
        db_expense.description = expense.description
        db_expense.amount = expense.amount
        db_expense.date = expense.date
        db_expense.category = expense.category.name
        db_expense.payer_id = expense.payer_id
        db_expense.payment_type = expense.payment_type
        db_expense.installments = expense.installments
        db_expense.installment_no = expense.installment_no
        db_expense.split_strategy = self._serialize_split_strategy(expense.split_strategy)
        db_expense.currency = getattr(expense, "currency", "ARS")

        # Commit the changes to the database
        self.session.commit()
        print(f"Successfully updated expense with ID: {expense.id}")

    def set_recurring_template_id(self, expense_id: int, template_id: int) -> None:
        """Tag an expense row with the recurring group expense template that produced it."""
        db_expense = self.session.query(ExpenseModel).filter(ExpenseModel.id == expense_id).first()
        if not db_expense:
            raise ValueError(f"Expense with ID {expense_id} not found.")
        db_expense.recurring_template_id = template_id
        self.session.commit()

    def reassign_expense_to_monthly_share(self, expense_id: int, year: int, month: int, group_id: int) -> None:
        """Move an expense to the monthly share identified by group/year/month."""
        db_expense = self.session.query(ExpenseModel).filter(ExpenseModel.id == expense_id).first()
        if not db_expense:
            raise ValueError(f"Expense with ID {expense_id} not found.")
        db_share = (
            self.session.query(MonthlyShareModel)
            .filter(
                MonthlyShareModel.year == year,
                MonthlyShareModel.month == month,
                MonthlyShareModel.group_id == group_id,
            )
            .first()
        )
        if not db_share:
            raise ValueError(f"Monthly share for {year}-{month} group {group_id} not found.")
        db_expense.monthly_share_id = db_share.id
        self.session.commit()

    def _to_domain_expense(self, db_expense: ExpenseModel) -> Expense:
        """Convert database model to domain model."""
        category = Category()
        category.name = db_expense.category

        split_strategy = self._deserialize_split_strategy(db_expense.split_strategy)

        return Expense(
            id=db_expense.id,
            description=db_expense.description,
            amount=db_expense.amount,
            date=db_expense.date,
            category=category,
            payer_id=db_expense.payer_id,
            payment_type=db_expense.payment_type,
            installments=db_expense.installments,
            installment_no=db_expense.installment_no,
            split_strategy=split_strategy,
            parent_expense_id=db_expense.parent_expense_id,
            recurring_template_id=db_expense.recurring_template_id,
            currency=db_expense.currency,
        )

    def find_similar_expenses(  # pylint: disable=too-many-arguments, too-many-positional-arguments, too-many-locals
        self,
        group_id: int,
        year: int,
        month: int,
        amount: float,
        description: str,
        expense_date: date,
        currency: str = "ARS",
    ) -> List[Expense]:
        """Find parent expenses that may be duplicates of a new entry.

        Two independent signals, each compared against the *purchase total* rather than the
        row's own `amount` — a credit parent row's `amount` is just one installment's share, so
        a credit purchase of N cuotas is reconstructed as `amount * installments` first:

        - same date + nearly the same purchase total (`SAME_DAY_MARGIN`), regardless of which
          monthly share the row landed in.
          A credit expense is filed a month ahead of its own `date` (see CLAUDE.md), so pinning
          this signal to the requested year/month would miss every credit purchase dated in that
          month — which is exactly the case this exists to catch.
        - close purchase total (`SAME_NAME_MARGIN`) + same description (the trailing " (n/N)" installment suffix
          stripped before comparing), scoped to the month the new expense would land in: its own
          month, or the next one if it turns out to be credit. The payment type of the
          not-yet-created expense isn't known here, so both candidate months are considered
          instead of guessing.

        Both signals are restricted to the same `currency` — a same-looking amount in a
        different currency is not a duplicate. The closest amount comes first: callers show one.
        """
        next_year, next_month = (year + 1, 1) if month == 12 else (year, month + 1)
        normalized_query_description = _strip_installment_suffix(description).strip().lower()

        def purchase_total(row: ExpenseModel) -> float:
            return row.amount * row.installments if row.payment_type == PaymentType.CREDIT else row.amount

        date_candidates = (
            self.session.query(ExpenseModel)
            .filter(
                ExpenseModel.group_id == group_id,
                ExpenseModel.installment_no == 1,
                ExpenseModel.currency == currency,
                ExpenseModel.date == expense_date,
            )
            .all()
        )
        matches: Dict[int, ExpenseModel] = {
            e.id: e for e in date_candidates if is_close_amount(purchase_total(e), amount, SAME_DAY_MARGIN)
        }

        description_candidates = (
            self.session.query(ExpenseModel)
            .join(MonthlyShareModel, ExpenseModel.monthly_share_id == MonthlyShareModel.id)
            .filter(
                ExpenseModel.group_id == group_id,
                ExpenseModel.installment_no == 1,
                ExpenseModel.currency == currency,
                or_(
                    and_(MonthlyShareModel.year == year, MonthlyShareModel.month == month),
                    and_(MonthlyShareModel.year == next_year, MonthlyShareModel.month == next_month),
                ),
            )
            .all()
        )
        for e in description_candidates:
            same_description = _strip_installment_suffix(e.description).strip().lower() == normalized_query_description
            if same_description and is_close_amount(purchase_total(e), amount, SAME_NAME_MARGIN):
                matches[e.id] = e

        closest_first = sorted(matches.values(), key=lambda e: amount_gap(purchase_total(e), amount))
        return [self._to_domain_expense(e) for e in closest_first]

    def count_recent_expenses_by_group(
        self, payer_id: int, since: date, category: Optional[str] = None
    ) -> Dict[int, int]:
        """Purchases per group since a date, to rank where a new expense probably belongs.

        Counts only first installments (one row per purchase) and skips internal categories.
        """
        purchases = func.count(ExpenseModel.id)  # pylint: disable=not-callable
        query = self.session.query(ExpenseModel.group_id, purchases).filter(
            ExpenseModel.payer_id == payer_id,
            ExpenseModel.installment_no == 1,
            ExpenseModel.date >= since,
            ExpenseModel.category.notin_(["balance", "prestamo"]),
        )
        if category is not None:
            query = query.filter(ExpenseModel.category == category)
        return dict(query.group_by(ExpenseModel.group_id).all())


_DEFAULT_EXPENSE_DATA: Dict = {
    "service": None,
    "description": None,
    "amount": None,
    "date": None,
    "category": None,
    "payer_id": None,
    "payment_type": None,
    "installments": 1,
    "split_strategy": None,
}


# Top-level keys on the estado dict that are NOT part of expense_data but must survive
# across requests.  We serialise them into expense_data with a "_sess_" prefix so no
# DB migration is required.
_SESSION_TOPLEVEL_KEYS = ("group_id", "group_name", "known_group_ids", "pending_invitation_token")


class ChatSessionRepository:
    """Persists chatbot conversation state keyed by telephone number."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def get_or_create(self, telephone: str) -> Dict:
        """Return the current session state dict, creating a default one if absent."""
        row = self.session.get(ChatSessionModel, telephone)
        if row is None:
            return {"estado": "inicial", "expense_data": dict(_DEFAULT_EXPENSE_DATA)}

        raw = dict(row.expense_data or _DEFAULT_EXPENSE_DATA)

        # Separate session-level keys from expense-level keys
        session_extras: Dict = {}
        expense_data: Dict = {}
        for k, v in raw.items():
            if k.startswith("_sess_"):
                session_extras[k[len("_sess_") :]] = v  # noqa: E203
            else:
                expense_data[k] = v

        result: Dict = {"estado": row.estado, "expense_data": expense_data or dict(_DEFAULT_EXPENSE_DATA)}
        result.update(session_extras)
        return result

    def save(self, telephone: str, state: Dict) -> None:
        """Upsert the session state for telephone."""
        expense_data = dict(state.get("expense_data") or _DEFAULT_EXPENSE_DATA)

        # Persist top-level session keys alongside expense data
        for key in _SESSION_TOPLEVEL_KEYS:
            if key in state and state[key] is not None:
                expense_data[f"_sess_{key}"] = state[key]
            else:
                expense_data.pop(f"_sess_{key}", None)

        row = self.session.get(ChatSessionModel, telephone)
        if row is None:
            row = ChatSessionModel(
                telephone=telephone,
                estado=state["estado"],
                expense_data=expense_data,
                updated_at=datetime.utcnow(),
            )
            self.session.add(row)
        else:
            row.estado = state["estado"]
            row.expense_data = expense_data
            row.updated_at = datetime.utcnow()
        self.session.commit()

    def claim_estado(self, telephone: str, estado: str) -> bool:
        """Move this phone's session to `estado`; True only for the call that moved it.

        One atomic upsert, so two webhook deliveries racing for the same phone cannot both
        see "not yet" — exactly one gets True. Creates the row if the phone never chatted, and
        leaves `expense_data` (the group picked, a half-loaded expense) as it was.
        """
        stmt = (
            pg_insert(ChatSessionModel)
            .values(
                telephone=telephone,
                estado=estado,
                expense_data=dict(_DEFAULT_EXPENSE_DATA),
                updated_at=datetime.utcnow(),
            )
            .on_conflict_do_update(
                index_elements=[ChatSessionModel.telephone],
                set_={"estado": estado, "updated_at": datetime.utcnow()},
                where=ChatSessionModel.estado != estado,
            )
            .returning(ChatSessionModel.telephone)
        )
        claimed = self.session.execute(stmt).first() is not None
        self.session.commit()
        return claimed


class ProcessedMessageRepository:
    """Tracks processed WhatsApp message IDs to deduplicate webhook retries."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def mark_if_new(self, message_id: str) -> bool:
        """Insert message_id if not already present. Returns True if new, False if duplicate."""
        self._cleanup_old()
        existing = self.session.get(ProcessedMessageModel, message_id)
        if existing is not None:
            return False
        self.session.add(ProcessedMessageModel(message_id=message_id, processed_at=datetime.utcnow()))
        self.session.commit()
        return True

    def _cleanup_old(self) -> None:
        """Delete entries older than 24 hours to keep the table small."""
        cutoff = datetime.utcnow() - timedelta(hours=24)
        self.session.query(ProcessedMessageModel).filter(ProcessedMessageModel.processed_at < cutoff).delete()
        self.session.commit()


class PushSubscriptionRepository:
    """Stores the browsers a member registered for web push."""

    def __init__(self, session: Session):
        self.session = session

    def save(self, member_id: int, endpoint: str, p256dh: str, auth: str) -> PushSubscriptionModel:
        """Register a device, or refresh it if this endpoint is already known.

        Browsers re-send the same endpoint on every subscribe call; inserting again would mean
        sending every notification twice to the same device.
        """
        existing = self.session.query(PushSubscriptionModel).filter(PushSubscriptionModel.endpoint == endpoint).first()
        if existing:
            existing.member_id = member_id
            existing.p256dh = p256dh
            existing.auth = auth
            self.session.commit()
            return existing

        subscription = PushSubscriptionModel(member_id=member_id, endpoint=endpoint, p256dh=p256dh, auth=auth)
        self.session.add(subscription)
        self.session.commit()
        return subscription

    def list_for_member(self, member_id: int) -> list[PushSubscriptionModel]:
        """Every device this member registered."""
        return self.session.query(PushSubscriptionModel).filter(PushSubscriptionModel.member_id == member_id).all()

    def has_any(self, member_id: int) -> bool:
        """True when the member can receive push at all."""
        return (
            self.session.query(PushSubscriptionModel).filter(PushSubscriptionModel.member_id == member_id).count() > 0
        )

    def delete_by_endpoint(self, endpoint: str) -> None:
        """Drop a dead device. Called when the push service reports it is gone."""
        self.session.query(PushSubscriptionModel).filter(PushSubscriptionModel.endpoint == endpoint).delete()
        self.session.commit()

    def delete_for_member(self, member_id: int, endpoint: str) -> None:
        """Unsubscribe one of the member's own devices."""
        self.session.query(PushSubscriptionModel).filter(
            PushSubscriptionModel.member_id == member_id,
            PushSubscriptionModel.endpoint == endpoint,
        ).delete()
        self.session.commit()


class GroupRepository:
    """Manages groups and group memberships."""

    def __init__(self, session: Session):
        """Initialize group repository."""
        self.session = session

    def create(
        self, name: str, group_type: GroupType = GroupType.REGULAR, owner_member_id: Optional[int] = None
    ) -> Group:
        """Create a new active group."""
        model = GroupModel(name=name, status="active", group_type=group_type.value, owner_member_id=owner_member_id)
        self.session.add(model)
        self.session.flush()
        self.session.commit()
        return self._to_domain(model)

    def get(self, group_id: int) -> Optional[Group]:
        """Return a group by ID, or None if not found or deleted."""
        model = self.session.query(GroupModel).filter(GroupModel.id == group_id, GroupModel.status != "deleted").first()
        return self._to_domain(model) if model else None

    def get_personal_for_owner(self, member_id: int) -> Optional[Group]:
        """Return the personal group for the given owner, or None if it doesn't exist yet."""
        model = (
            self.session.query(GroupModel)
            .filter(
                GroupModel.owner_member_id == member_id,
                GroupModel.group_type == GroupType.PERSONAL.value,
                GroupModel.status != "deleted",
            )
            .first()
        )
        return self._to_domain(model) if model else None

    def list_for_member(self, member_id: int, include_personal: bool = False, archived: bool = False) -> list[Group]:
        """Return the member's active groups.

        `archived` selects which side of the member's own archive to return. It defaults to
        False so every existing caller keeps today's behaviour.
        """
        archived_filter = (
            GroupMembershipModel.archived_at.isnot(None) if archived else GroupMembershipModel.archived_at.is_(None)
        )
        query = (
            self.session.query(GroupModel)
            .join(GroupMembershipModel, GroupModel.id == GroupMembershipModel.group_id)
            .filter(
                GroupMembershipModel.member_id == member_id,
                GroupModel.status == "active",
                archived_filter,
            )
        )
        if not include_personal:
            query = query.filter(GroupModel.group_type != GroupType.PERSONAL.value)
        return [self._to_domain(m) for m in query.all()]

    def set_archived(self, group_id: int, member_id: int, archived: bool) -> None:
        """Archive or unarchive a group for one member only."""
        membership = (
            self.session.query(GroupMembershipModel)
            .filter(
                GroupMembershipModel.group_id == group_id,
                GroupMembershipModel.member_id == member_id,
            )
            .first()
        )
        if not membership:
            raise ValueError(f"Member {member_id} is not a member of group {group_id}")
        membership.archived_at = datetime.utcnow() if archived else None
        self.session.commit()

    def list_archived_member_ids(self, group_id: int) -> list[int]:
        """Return the members who have archived this group."""
        rows = (
            self.session.query(GroupMembershipModel.member_id)
            .filter(
                GroupMembershipModel.group_id == group_id,
                GroupMembershipModel.archived_at.isnot(None),
            )
            .all()
        )
        return [row[0] for row in rows]

    def update_name(self, group_id: int, name: str) -> Group:
        """Rename a group."""
        model = self.session.query(GroupModel).filter(GroupModel.id == group_id).first()
        if not model:
            raise ValueError(f"Group {group_id} not found")
        model.name = name
        self.session.flush()
        self.session.commit()
        return self._to_domain(model)

    def set_status(self, group_id: int, status: GroupStatus) -> Group:
        """Set the status of a group (active, closed, deleted)."""
        model = self.session.query(GroupModel).filter(GroupModel.id == group_id).first()
        if not model:
            raise ValueError(f"Group {group_id} not found")
        model.status = status.value
        self.session.flush()
        self.session.commit()
        return self._to_domain(model)

    def add_member(self, group_id: int, member_id: int) -> None:
        """Add a member to a group (idempotent)."""
        group_model = self.session.query(GroupModel).filter(GroupModel.id == group_id).first()
        if group_model and group_model.group_type == GroupType.PERSONAL.value:
            # Idempotency check: if this exact member is already in, return silently
            existing = (
                self.session.query(GroupMembershipModel)
                .filter(
                    GroupMembershipModel.group_id == group_id,
                    GroupMembershipModel.member_id == member_id,
                )
                .first()
            )
            if existing:
                return
            # For personal groups, the DB's uq_group_member constraint enforces single-member;
            # if a race causes a duplicate attempt, re-raise as a domain error
            try:
                self.session.add(GroupMembershipModel(group_id=group_id, member_id=member_id))
                self.session.flush()
                self.session.commit()
            except IntegrityError as exc:
                self.session.rollback()
                raise ValueError(f"Cannot add a second member to personal group {group_id}") from exc
            return
        existing = (
            self.session.query(GroupMembershipModel)
            .filter(
                GroupMembershipModel.group_id == group_id,
                GroupMembershipModel.member_id == member_id,
            )
            .first()
        )
        if not existing:
            self.session.add(GroupMembershipModel(group_id=group_id, member_id=member_id))
            self.session.flush()
            self.session.commit()

    def remove_member(self, group_id: int, member_id: int) -> None:
        """Remove a member from a group."""
        self.session.query(GroupMembershipModel).filter(
            GroupMembershipModel.group_id == group_id,
            GroupMembershipModel.member_id == member_id,
        ).delete()
        self.session.flush()
        self.session.commit()

    def list_members(self, group_id: int) -> list[Member]:
        """Return all members of a group as domain Member objects."""
        members = (
            self.session.query(MemberModel)
            .join(GroupMembershipModel, MemberModel.id == GroupMembershipModel.member_id)
            .filter(GroupMembershipModel.group_id == group_id)
            .all()
        )
        return [
            Member(
                id=m.id,
                name=m.name,
                telephone=m.telephone,
                email=m.email,
                hashed_password=m.hashed_password,
                phone_verified_at=m.phone_verified_at,
                notification_preference=m.notification_preference,
                last_wpp_chat_datetime=m.last_wpp_chat_datetime,
            )
            for m in members
        ]

    def is_member(self, group_id: int, member_id: int) -> bool:
        """Return True if member_id belongs to group_id."""
        return (
            self.session.query(GroupMembershipModel)
            .filter(
                GroupMembershipModel.group_id == group_id,
                GroupMembershipModel.member_id == member_id,
            )
            .first()
            is not None
        )

    def list_ids_for_member_all(self, member_id: int) -> list[int]:
        """Ids of every non-deleted group the member belongs to, archived and personal included."""
        rows = (
            self.session.query(GroupModel.id)
            .join(GroupMembershipModel, GroupModel.id == GroupMembershipModel.group_id)
            .filter(GroupMembershipModel.member_id == member_id, GroupModel.status != "deleted")
            .all()
        )
        ids = {row.id for row in rows}
        personal = self.get_personal_for_owner(member_id)
        if personal is not None and personal.id is not None:
            ids.add(personal.id)
        return sorted(ids)

    def _to_domain(self, model: GroupModel) -> Group:
        """Convert ORM GroupModel to domain Group."""
        return Group(
            id=model.id,
            name=model.name,
            status=GroupStatus(model.status),
            group_type=GroupType(model.group_type),
            owner_member_id=model.owner_member_id,
            created_at=model.created_at,
            updated_at=model.updated_at,
        )


class InvitationRepository:
    """Manages group invitations."""

    def __init__(self, session: Session):
        self.session = session

    def create(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        self,
        group_id: int,
        inviter_id: int,
        channel: InvitationChannel,
        token: str,
        expires_at: datetime,
        invitee_member_id: Optional[int] = None,
        target: Optional[str] = None,
    ) -> InvitationModel:
        """Insert a new invitation row and return it."""
        row = InvitationModel(
            group_id=group_id,
            inviter_id=inviter_id,
            invitee_member_id=invitee_member_id,
            channel=channel,
            target=target,
            token=token,
            status=InvitationStatus.PENDING,
            created_at=datetime.utcnow(),
            expires_at=expires_at,
        )
        self.session.add(row)
        self.session.commit()
        self.session.refresh(row)
        return row

    def get_by_token(self, token: str) -> Optional[InvitationModel]:
        """Return the invitation with this token, or None."""
        return self.session.query(InvitationModel).filter(InvitationModel.token == token).first()

    def list_for_group(self, group_id: int, status: Optional[InvitationStatus] = None) -> List[InvitationModel]:
        """Return invitations for a group, optionally filtered by status."""
        q = self.session.query(InvitationModel).filter(InvitationModel.group_id == group_id)
        if status:
            q = q.filter(InvitationModel.status == status)
        return q.order_by(InvitationModel.created_at.desc()).all()

    def mark_accepted(self, invitation_id: int, accepted_by_member_id: int) -> InvitationModel:
        """Flip status to accepted."""
        row = self.session.query(InvitationModel).filter(InvitationModel.id == invitation_id).first()
        if not row:
            raise ValueError(f"Invitation {invitation_id} not found")
        row.status = InvitationStatus.ACCEPTED
        row.accepted_at = datetime.utcnow()
        row.accepted_by_member_id = accepted_by_member_id
        self.session.commit()
        self.session.refresh(row)
        return row

    def revoke(self, invitation_id: int) -> InvitationModel:
        """Flip status to revoked."""
        row = self.session.query(InvitationModel).filter(InvitationModel.id == invitation_id).first()
        if not row:
            raise ValueError(f"Invitation {invitation_id} not found")
        row.status = InvitationStatus.REVOKED
        self.session.commit()
        return row

    def latest_pending_for_member(self, member_id: int) -> Optional[InvitationModel]:
        """Return the most recent pending invitation for a stub member."""
        return (
            self.session.query(InvitationModel)
            .filter(
                InvitationModel.invitee_member_id == member_id,
                InvitationModel.status == InvitationStatus.PENDING,
            )
            .order_by(InvitationModel.created_at.desc())
            .first()
        )


class GroupJoinLinkRepository:
    """Manages reusable group join links."""

    def __init__(self, session: Session):
        self.session = session

    def get_or_create(self, group_id: int, created_by_member_id: int, token: str) -> GroupJoinLinkModel:
        """Return existing link for the group, or create one with the provided token."""
        existing = self.session.query(GroupJoinLinkModel).filter(GroupJoinLinkModel.group_id == group_id).first()
        if existing:
            return existing
        row = GroupJoinLinkModel(
            group_id=group_id,
            token=token,
            created_at=datetime.utcnow(),
            created_by_member_id=created_by_member_id,
        )
        self.session.add(row)
        self.session.commit()
        self.session.refresh(row)
        return row

    def rotate(self, group_id: int, new_token: str) -> GroupJoinLinkModel:
        """Replace the token for an existing join link."""
        row = self.session.query(GroupJoinLinkModel).filter(GroupJoinLinkModel.group_id == group_id).first()
        if not row:
            raise ValueError(f"No join link for group {group_id}")
        row.token = new_token
        self.session.commit()
        return row

    def get_by_token(self, token: str) -> Optional[GroupJoinLinkModel]:
        """Return the join link with this token, or None."""
        return self.session.query(GroupJoinLinkModel).filter(GroupJoinLinkModel.token == token).first()


class IncomeRepository:
    """Manages recurring income templates and income instances for personal groups."""

    def __init__(self, session: Session):
        self.session = session

    # --- RecurringIncome (templates) ---

    def create_recurring(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        self,
        owner_member_id: int,
        personal_group_id: int,
        label: str,
        amount: float,
        start_year: int,
        start_month: int,
        currency: str = "ARS",
    ) -> RecurringIncome:
        """Create a new recurring income template with an explicit start month."""
        model = RecurringIncomeModel(
            owner_member_id=owner_member_id,
            personal_group_id=personal_group_id,
            label=label,
            amount=amount,
            currency=currency,
            active=True,
            start_year=start_year,
            start_month=start_month,
        )
        self.session.add(model)
        self.session.flush()
        self.session.commit()
        return self._recurring_to_domain(model)

    def list_recurring(self, personal_group_id: int, active_only: bool = False) -> list[RecurringIncome]:
        """Return recurring income templates for the group. Includes inactive by default."""
        query = self.session.query(RecurringIncomeModel).filter(
            RecurringIncomeModel.personal_group_id == personal_group_id
        )
        if active_only:
            query = query.filter(RecurringIncomeModel.active.is_(True))
        return [self._recurring_to_domain(m) for m in query.order_by(RecurringIncomeModel.id).all()]

    def get_recurring(self, income_id: int) -> Optional[RecurringIncome]:
        """Return a recurring income template by ID, or None."""
        model = self.session.query(RecurringIncomeModel).filter(RecurringIncomeModel.id == income_id).first()
        return self._recurring_to_domain(model) if model else None

    def update_recurring(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        self,
        income_id: int,
        label: Optional[str] = None,
        amount: Optional[float] = None,
        active: Optional[bool] = None,
        currency: Optional[str] = None,
    ) -> RecurringIncome:
        """Update fields on a recurring income template."""
        model = self.session.query(RecurringIncomeModel).filter(RecurringIncomeModel.id == income_id).first()
        if not model:
            raise ValueError(f"RecurringIncome {income_id} not found")
        if label is not None:
            model.label = label
        if amount is not None:
            model.amount = amount
        if active is not None:
            model.active = active
        if currency is not None:
            model.currency = currency
        self.session.flush()
        self.session.commit()
        return self._recurring_to_domain(model)

    def delete_recurring(self, income_id: int) -> None:
        """Delete a recurring income template. Only allowed when no instances reference it."""
        if self.has_instances(income_id):
            raise ValueError(
                f"Cannot delete RecurringIncome {income_id}: instances reference it. "
                "Deactivate it instead (set active=False)."
            )
        self.session.query(RecurringIncomeModel).filter(RecurringIncomeModel.id == income_id).delete()
        self.session.commit()

    def has_instances(self, income_id: int) -> bool:
        """Return True if any income instances reference this template."""
        count = (
            self.session.query(IncomeInstanceModel).filter(IncomeInstanceModel.recurring_income_id == income_id).count()
        )
        return count > 0

    # --- IncomeInstance ---

    def upsert_recurring_instance(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        self,
        personal_group_id: int,
        owner_member_id: int,
        year: int,
        month: int,
        recurring_income_id: int,
        label: str,
        amount: float,
        currency: str = "ARS",
    ) -> IncomeInstance:
        """Get-or-create a recurring income snapshot for (group, year, month, template).

        Idempotent: if the snapshot already exists, returns it unchanged (forward-only semantics for past months).
        """
        existing = (
            self.session.query(IncomeInstanceModel)
            .filter(
                IncomeInstanceModel.personal_group_id == personal_group_id,
                IncomeInstanceModel.year == year,
                IncomeInstanceModel.month == month,
                IncomeInstanceModel.recurring_income_id == recurring_income_id,
                IncomeInstanceModel.source == "recurring",
            )
            .first()
        )
        if existing:
            return self._instance_to_domain(existing)
        model = IncomeInstanceModel(
            personal_group_id=personal_group_id,
            owner_member_id=owner_member_id,
            year=year,
            month=month,
            source="recurring",
            recurring_income_id=recurring_income_id,
            label=label,
            amount=amount,
            currency=currency,
        )
        try:
            self.session.add(model)
            self.session.flush()
            self.session.commit()
            return self._instance_to_domain(model)
        except IntegrityError:
            self.session.rollback()
            # Another concurrent call already created the instance — return it
            winner = (
                self.session.query(IncomeInstanceModel)
                .filter(
                    IncomeInstanceModel.personal_group_id == personal_group_id,
                    IncomeInstanceModel.year == year,
                    IncomeInstanceModel.month == month,
                    IncomeInstanceModel.recurring_income_id == recurring_income_id,
                    IncomeInstanceModel.source == "recurring",
                )
                .first()
            )
            return self._instance_to_domain(winner)

    def update_recurring_instance_for_month(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        self,
        personal_group_id: int,
        recurring_income_id: int,
        year: int,
        month: int,
        new_label: str,
        new_amount: float,
        new_currency: Optional[str] = None,
    ) -> None:
        """Update an existing recurring income snapshot for the given (group, year, month).

        No-op if no snapshot exists yet. The caller is responsible for ensuring this is only
        called for the current month.
        """
        values: dict = {"label": new_label, "amount": new_amount}
        if new_currency is not None:
            values["currency"] = new_currency
        self.session.query(IncomeInstanceModel).filter(
            IncomeInstanceModel.personal_group_id == personal_group_id,
            IncomeInstanceModel.recurring_income_id == recurring_income_id,
            IncomeInstanceModel.year == year,
            IncomeInstanceModel.month == month,
            IncomeInstanceModel.source == "recurring",
        ).update(values)
        self.session.commit()

    def update_recurring_instances_from_month_onwards(  # pylint: disable=too-many-arguments,too-many-positional-arguments  # noqa: E501
        self,
        personal_group_id: int,
        recurring_income_id: int,
        year: int,
        month: int,
        new_label: str,
        new_amount: float,
        new_currency: Optional[str] = None,
    ) -> None:
        """Bulk-update all existing recurring snapshots from (year, month) onwards.

        Past months (before the given year/month) are left unchanged (forward-only semantics).
        Not-yet-materialized future months will pick up the new template amount automatically.
        """

        values: dict = {"label": new_label, "amount": new_amount}
        if new_currency is not None:
            values["currency"] = new_currency
        self.session.query(IncomeInstanceModel).filter(
            IncomeInstanceModel.personal_group_id == personal_group_id,
            IncomeInstanceModel.recurring_income_id == recurring_income_id,
            IncomeInstanceModel.source == "recurring",
            or_(
                IncomeInstanceModel.year > year,
                and_(IncomeInstanceModel.year == year, IncomeInstanceModel.month >= month),
            ),
        ).update(values)
        self.session.commit()

    def delete_recurring_instance_for_month(
        self, personal_group_id: int, recurring_income_id: int, year: int, month: int
    ) -> None:
        """Delete the recurring snapshot for a specific month (used when deactivating a template)."""
        self.session.query(IncomeInstanceModel).filter(
            IncomeInstanceModel.personal_group_id == personal_group_id,
            IncomeInstanceModel.recurring_income_id == recurring_income_id,
            IncomeInstanceModel.year == year,
            IncomeInstanceModel.month == month,
            IncomeInstanceModel.source == "recurring",
        ).delete()
        self.session.commit()

    def create_variable_instance(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        self,
        personal_group_id: int,
        owner_member_id: int,
        year: int,
        month: int,
        label: str,
        amount: float,
        currency: str = "ARS",
        income_date: Optional[date] = None,
    ) -> IncomeInstance:
        """Create a one-off variable income entry for a specific month (`income_date` falls inside it)."""
        model = IncomeInstanceModel(
            personal_group_id=personal_group_id,
            owner_member_id=owner_member_id,
            year=year,
            month=month,
            source="variable",
            recurring_income_id=None,
            income_date=income_date,
            label=label,
            amount=amount,
            currency=currency,
        )
        self.session.add(model)
        self.session.flush()
        self.session.commit()
        return self._instance_to_domain(model)

    def list_instances_for_month(self, personal_group_id: int, year: int, month: int) -> list[IncomeInstance]:
        """Return all income instances for a group/month, ordered by ID."""
        models = (
            self.session.query(IncomeInstanceModel)
            .filter(
                IncomeInstanceModel.personal_group_id == personal_group_id,
                IncomeInstanceModel.year == year,
                IncomeInstanceModel.month == month,
            )
            .order_by(IncomeInstanceModel.id)
            .all()
        )
        return [self._instance_to_domain(m) for m in models]

    def get_instance(self, instance_id: int) -> Optional[IncomeInstance]:
        """Return an income instance by ID, or None."""
        model = self.session.query(IncomeInstanceModel).filter(IncomeInstanceModel.id == instance_id).first()
        return self._instance_to_domain(model) if model else None

    def find_similar_incomes(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        self, personal_group_id: int, income_date: date, amount: float, label: str, currency: str = "ARS"
    ) -> list[IncomeInstance]:
        """Income entries that may be duplicates of a new one-off — same signals as `find_similar_expenses`.

        Same currency, and either the same day or the same label within the month (recurring
        snapshots included), each with its own amount margin. The closest amount comes first.
        """
        normalized_label = label.strip().lower()
        month_incomes = self.list_instances_for_month(personal_group_id, income_date.year, income_date.month)

        def matches(income: IncomeInstance) -> bool:
            if income.currency != currency:
                return False
            if income.label.strip().lower() == normalized_label:
                return is_close_amount(income.amount, amount, SAME_NAME_MARGIN)
            return income.income_date == income_date and is_close_amount(income.amount, amount, SAME_DAY_MARGIN)

        return sorted(filter(matches, month_incomes), key=lambda i: amount_gap(i.amount, amount))

    def update_instance(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        self,
        instance_id: int,
        label: Optional[str] = None,
        amount: Optional[float] = None,
        currency: Optional[str] = None,
        income_date: Optional[date] = None,
    ) -> IncomeInstance:
        """Update an income instance. A new `income_date` also moves it to that day's month."""
        model = self.session.query(IncomeInstanceModel).filter(IncomeInstanceModel.id == instance_id).first()
        if not model:
            raise ValueError(f"IncomeInstance {instance_id} not found")
        if label is not None:
            model.label = label
        if amount is not None:
            model.amount = amount
        if currency is not None:
            model.currency = currency
        if income_date is not None:
            model.income_date = income_date
            model.year = income_date.year
            model.month = income_date.month
        self.session.flush()
        self.session.commit()
        return self._instance_to_domain(model)

    def delete_instance(self, instance_id: int) -> None:
        """Delete an income instance."""
        self.session.query(IncomeInstanceModel).filter(IncomeInstanceModel.id == instance_id).delete()
        self.session.commit()

    # --- Private helpers ---

    def delete_recurring_instances_from_month_onwards(
        self, personal_group_id: int, recurring_income_id: int, year: int, month: int
    ) -> None:
        """Delete all recurring snapshots for this template from (year, month) onwards."""

        self.session.query(IncomeInstanceModel).filter(
            IncomeInstanceModel.personal_group_id == personal_group_id,
            IncomeInstanceModel.recurring_income_id == recurring_income_id,
            IncomeInstanceModel.source == "recurring",
            or_(
                IncomeInstanceModel.year > year,
                and_(IncomeInstanceModel.year == year, IncomeInstanceModel.month >= month),
            ),
        ).delete()
        self.session.commit()

    def _recurring_to_domain(self, model: RecurringIncomeModel) -> RecurringIncome:
        return RecurringIncome(
            id=model.id,
            owner_member_id=model.owner_member_id,
            personal_group_id=model.personal_group_id,
            label=model.label,
            amount=model.amount,
            currency=model.currency,
            active=model.active,
            start_year=model.start_year,
            start_month=model.start_month,
            created_at=model.created_at,
            updated_at=model.updated_at,
        )

    def _instance_to_domain(self, model: IncomeInstanceModel) -> IncomeInstance:
        return IncomeInstance(
            id=model.id,
            personal_group_id=model.personal_group_id,
            owner_member_id=model.owner_member_id,
            year=model.year,
            month=model.month,
            source=model.source,
            income_date=model.income_date,
            recurring_income_id=model.recurring_income_id,
            label=model.label,
            amount=model.amount,
            currency=model.currency,
            created_at=model.created_at,
            updated_at=model.updated_at,
        )


class RecurringPersonalExpenseRepository:
    """Manages recurring personal expense templates and their monthly instances."""

    def __init__(self, session: Session):
        self.session = session

    # --- Templates ---

    def create(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        self,
        personal_group_id: int,
        owner_member_id: int,
        label: str,
        amount: float,
        category_name: str,
        start_year: Optional[int],
        start_month: Optional[int],
        currency: str = "ARS",
    ) -> RecurringPersonalExpense:
        """Create a new recurring personal expense template."""
        model = RecurringPersonalExpenseModel(
            personal_group_id=personal_group_id,
            owner_member_id=owner_member_id,
            label=label,
            amount=amount,
            currency=currency,
            category_name=category_name,
            active=True,
            start_year=start_year,
            start_month=start_month,
        )
        self.session.add(model)
        self.session.flush()
        self.session.commit()
        return self._to_domain(model)

    def list_for_group(self, personal_group_id: int, active_only: bool = False) -> list[RecurringPersonalExpense]:
        """Return recurring expense templates for the group. Includes inactive by default."""
        query = self.session.query(RecurringPersonalExpenseModel).filter(
            RecurringPersonalExpenseModel.personal_group_id == personal_group_id
        )
        if active_only:
            query = query.filter(RecurringPersonalExpenseModel.active.is_(True))
        return [self._to_domain(m) for m in query.order_by(RecurringPersonalExpenseModel.id).all()]

    def get(self, expense_id: int) -> Optional[RecurringPersonalExpense]:
        """Return a recurring expense template by ID, or None."""
        model = (
            self.session.query(RecurringPersonalExpenseModel)
            .filter(RecurringPersonalExpenseModel.id == expense_id)
            .first()
        )
        return self._to_domain(model) if model else None

    def update(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        self,
        expense_id: int,
        label: Optional[str] = None,
        amount: Optional[float] = None,
        category_name: Optional[str] = None,
        active: Optional[bool] = None,
        currency: Optional[str] = None,
    ) -> RecurringPersonalExpense:
        """Update fields on a recurring expense template."""
        model = (
            self.session.query(RecurringPersonalExpenseModel)
            .filter(RecurringPersonalExpenseModel.id == expense_id)
            .first()
        )
        if not model:
            raise ValueError(f"RecurringPersonalExpense {expense_id} not found")
        if label is not None:
            model.label = label
        if amount is not None:
            model.amount = amount
        if category_name is not None:
            model.category_name = category_name
        if active is not None:
            model.active = active
        if currency is not None:
            model.currency = currency
        self.session.flush()
        self.session.commit()
        return self._to_domain(model)

    def has_instances(self, expense_id: int) -> bool:
        """Return True if any instances reference this template."""
        count = (
            self.session.query(RecurringPersonalExpenseInstanceModel)
            .filter(RecurringPersonalExpenseInstanceModel.recurring_expense_id == expense_id)
            .count()
        )
        return count > 0

    def hard_delete(self, expense_id: int) -> None:
        """Delete the template entirely. Only call when no instances reference it."""
        self.session.query(RecurringPersonalExpenseModel).filter(
            RecurringPersonalExpenseModel.id == expense_id
        ).delete()
        self.session.commit()

    # --- Instances ---

    def upsert_instance(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        self,
        personal_group_id: int,
        recurring_expense_id: int,
        year: int,
        month: int,
        label: str,
        amount: float,
        category_name: str,
        currency: str = "ARS",
    ) -> RecurringPersonalExpenseInstance:
        """Get-or-create a recurring expense snapshot for (group, year, month, template).

        Idempotent: if the snapshot already exists, returns it unchanged (forward-only semantics).
        """
        existing = (
            self.session.query(RecurringPersonalExpenseInstanceModel)
            .filter(
                RecurringPersonalExpenseInstanceModel.personal_group_id == personal_group_id,
                RecurringPersonalExpenseInstanceModel.recurring_expense_id == recurring_expense_id,
                RecurringPersonalExpenseInstanceModel.year == year,
                RecurringPersonalExpenseInstanceModel.month == month,
            )
            .first()
        )
        if existing:
            return self._instance_to_domain(existing)
        model = RecurringPersonalExpenseInstanceModel(
            personal_group_id=personal_group_id,
            recurring_expense_id=recurring_expense_id,
            year=year,
            month=month,
            label=label,
            amount=amount,
            currency=currency,
            category_name=category_name,
        )
        try:
            self.session.add(model)
            self.session.flush()
            self.session.commit()
            return self._instance_to_domain(model)
        except IntegrityError:
            self.session.rollback()
            # Another concurrent call already created the instance — return it
            winner = (
                self.session.query(RecurringPersonalExpenseInstanceModel)
                .filter(
                    RecurringPersonalExpenseInstanceModel.personal_group_id == personal_group_id,
                    RecurringPersonalExpenseInstanceModel.recurring_expense_id == recurring_expense_id,
                    RecurringPersonalExpenseInstanceModel.year == year,
                    RecurringPersonalExpenseInstanceModel.month == month,
                )
                .first()
            )
            return self._instance_to_domain(winner)

    def list_instances_for_month(
        self, personal_group_id: int, year: int, month: int
    ) -> list[RecurringPersonalExpenseInstance]:
        """Return all recurring expense instances for a group/month, ordered by ID."""
        models = (
            self.session.query(RecurringPersonalExpenseInstanceModel)
            .filter(
                RecurringPersonalExpenseInstanceModel.personal_group_id == personal_group_id,
                RecurringPersonalExpenseInstanceModel.year == year,
                RecurringPersonalExpenseInstanceModel.month == month,
            )
            .order_by(RecurringPersonalExpenseInstanceModel.id)
            .all()
        )
        return [self._instance_to_domain(m) for m in models]

    def update_instances_from_month_onwards(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        self,
        personal_group_id: int,
        recurring_expense_id: int,
        year: int,
        month: int,
        new_label: str,
        new_amount: float,
        new_category_name: str,
        new_currency: Optional[str] = None,
    ) -> None:
        """Bulk-update label/amount/category_name for all instances from (year, month) onwards."""

        values: dict = {"label": new_label, "amount": new_amount, "category_name": new_category_name}
        if new_currency is not None:
            values["currency"] = new_currency
        self.session.query(RecurringPersonalExpenseInstanceModel).filter(
            RecurringPersonalExpenseInstanceModel.personal_group_id == personal_group_id,
            RecurringPersonalExpenseInstanceModel.recurring_expense_id == recurring_expense_id,
            or_(
                RecurringPersonalExpenseInstanceModel.year > year,
                and_(
                    RecurringPersonalExpenseInstanceModel.year == year,
                    RecurringPersonalExpenseInstanceModel.month >= month,
                ),
            ),
        ).update(values)
        self.session.commit()

    def delete_instances_from_month_onwards(
        self,
        personal_group_id: int,
        recurring_expense_id: int,
        year: int,
        month: int,
    ) -> None:
        """Delete all instances for this template from (year, month) onwards."""

        self.session.query(RecurringPersonalExpenseInstanceModel).filter(
            RecurringPersonalExpenseInstanceModel.personal_group_id == personal_group_id,
            RecurringPersonalExpenseInstanceModel.recurring_expense_id == recurring_expense_id,
            or_(
                RecurringPersonalExpenseInstanceModel.year > year,
                and_(
                    RecurringPersonalExpenseInstanceModel.year == year,
                    RecurringPersonalExpenseInstanceModel.month >= month,
                ),
            ),
        ).delete()
        self.session.commit()

    # --- Private helpers ---

    def _to_domain(self, model: RecurringPersonalExpenseModel) -> RecurringPersonalExpense:
        return RecurringPersonalExpense(
            id=model.id,
            personal_group_id=model.personal_group_id,
            owner_member_id=model.owner_member_id,
            label=model.label,
            amount=model.amount,
            currency=model.currency,
            category_name=model.category_name,
            active=model.active,
            start_year=model.start_year,
            start_month=model.start_month,
            created_at=model.created_at,
            updated_at=model.updated_at,
        )

    def _instance_to_domain(self, model: RecurringPersonalExpenseInstanceModel) -> RecurringPersonalExpenseInstance:
        return RecurringPersonalExpenseInstance(
            id=model.id,
            personal_group_id=model.personal_group_id,
            recurring_expense_id=model.recurring_expense_id,
            year=model.year,
            month=model.month,
            label=model.label,
            amount=model.amount,
            currency=model.currency,
            category_name=model.category_name,
            created_at=model.created_at,
        )


class RecurringGroupExpenseRepository:
    """Manages recurring group expense templates and their monthly idempotency instances."""

    def __init__(self, session: Session):
        self.session = session

    # --- Templates ---

    def create(self, group_id: int, data: RecurringGroupExpenseCreate) -> RecurringGroupExpenseResponse:
        """Create a new recurring group expense template."""
        model = RecurringGroupExpenseModel(
            group_id=group_id,
            description=data.description,
            amount=data.amount,
            category=data.category,
            payer_id=data.payer_id,
            payment_type=data.payment_type,
            split_strategy=self._serialize_split_strategy(data.split_strategy),
            start_year=data.start_year,
            start_month=data.start_month,
            active=True,
            currency=getattr(data, "currency", "ARS") or "ARS",
        )
        self.session.add(model)
        self.session.flush()
        self.session.commit()
        return self._to_schema(model)

    def list_for_group(self, group_id: int, active_only: bool = True) -> List[RecurringGroupExpenseResponse]:
        """List recurring expense templates for a group."""
        query = self.session.query(RecurringGroupExpenseModel).filter(RecurringGroupExpenseModel.group_id == group_id)
        if active_only:
            query = query.filter(RecurringGroupExpenseModel.active.is_(True))
        return [self._to_schema(m) for m in query.order_by(RecurringGroupExpenseModel.id).all()]

    def get(self, template_id: int) -> Optional[RecurringGroupExpenseResponse]:
        """Get a template by id."""
        model = (
            self.session.query(RecurringGroupExpenseModel).filter(RecurringGroupExpenseModel.id == template_id).first()
        )
        return self._to_schema(model) if model else None

    def update(self, template_id: int, data: RecurringGroupExpenseUpdate) -> Optional[RecurringGroupExpenseResponse]:
        """Update template fields (patch semantics — only non-None fields are updated)."""
        model = (
            self.session.query(RecurringGroupExpenseModel).filter(RecurringGroupExpenseModel.id == template_id).first()
        )
        if not model:
            return None
        if data.description is not None:
            model.description = data.description
        if data.amount is not None:
            model.amount = data.amount
        if data.category is not None:
            model.category = data.category
        if data.payer_id is not None:
            model.payer_id = data.payer_id
        if data.payment_type is not None:
            model.payment_type = data.payment_type
        if data.split_strategy is not None:
            model.split_strategy = self._serialize_split_strategy(data.split_strategy)
        if data.start_year is not None:
            model.start_year = data.start_year
        if data.start_month is not None:
            model.start_month = data.start_month
        if data.active is not None:
            model.active = data.active
        if data.currency is not None:
            model.currency = data.currency
        model.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
        self.session.flush()
        self.session.commit()
        return self._to_schema(model)

    def has_instances(self, template_id: int) -> bool:
        """True if any instance records exist for this template."""
        count = (
            self.session.query(RecurringGroupExpenseInstanceModel)
            .filter(RecurringGroupExpenseInstanceModel.recurring_expense_id == template_id)
            .count()
        )
        return count > 0

    def deactivate(self, template_id: int) -> None:
        """Set active=False on the template (soft delete — keeps historical expense rows)."""
        model = (
            self.session.query(RecurringGroupExpenseModel).filter(RecurringGroupExpenseModel.id == template_id).first()
        )
        if model:
            model.active = False
            self.session.flush()
            self.session.commit()

    def hard_delete(self, template_id: int) -> None:
        """Delete the template row entirely (cascades to instances, sets NULL on expenses)."""
        self.session.query(RecurringGroupExpenseModel).filter(RecurringGroupExpenseModel.id == template_id).delete()
        self.session.commit()

    # --- Instances ---

    def upsert_instance(self, template_id: int, group_id: int, year: int, month: int) -> bool:
        """Idempotent create of an instance record.

        Returns True if newly created, False if already existed.
        Uses IntegrityError catch on the unique constraint (uq_recurring_group_expense_instance).
        """
        existing = (
            self.session.query(RecurringGroupExpenseInstanceModel)
            .filter(
                RecurringGroupExpenseInstanceModel.recurring_expense_id == template_id,
                RecurringGroupExpenseInstanceModel.group_id == group_id,
                RecurringGroupExpenseInstanceModel.year == year,
                RecurringGroupExpenseInstanceModel.month == month,
            )
            .first()
        )
        if existing:
            return False
        model = RecurringGroupExpenseInstanceModel(
            recurring_expense_id=template_id,
            group_id=group_id,
            year=year,
            month=month,
        )
        try:
            self.session.add(model)
            self.session.flush()
            self.session.commit()
            return True
        except IntegrityError:
            self.session.rollback()
            return False

    def update_instances_from_month_onwards(
        self, template_id: int, year: int, month: int, data: RecurringGroupExpenseUpdate
    ) -> None:
        """Instances are pure idempotency guards with no updateable data.

        When a template is edited, delete instances from the edited month onwards so they
        re-materialize with updated values on next read.
        """
        self.delete_instances_from_month_onwards(template_id, year, month)

    def delete_instances_from_month_onwards(self, template_id: int, year: int, month: int) -> None:
        """Delete instance records and their materialized expense rows from (year, month) onwards.

        Uses: year > given_year OR (year == given_year AND month >= given_month).
        Deletes both the idempotency instance rows and the corresponding Expense rows so the
        materializer re-creates them with up-to-date data on the next monthly share read.
        """
        from sqlalchemy import extract  # pylint: disable=import-outside-toplevel

        self.session.query(RecurringGroupExpenseInstanceModel).filter(
            RecurringGroupExpenseInstanceModel.recurring_expense_id == template_id,
            or_(
                RecurringGroupExpenseInstanceModel.year > year,
                and_(
                    RecurringGroupExpenseInstanceModel.year == year,
                    RecurringGroupExpenseInstanceModel.month >= month,
                ),
            ),
        ).delete()

        # Also remove the materialized expense rows so they re-materialize with fresh data.
        self.session.query(ExpenseModel).filter(
            ExpenseModel.recurring_template_id == template_id,
            or_(
                extract("year", ExpenseModel.date) > year,
                and_(
                    extract("year", ExpenseModel.date) == year,
                    extract("month", ExpenseModel.date) >= month,
                ),
            ),
        ).delete(synchronize_session=False)

        self.session.commit()

    # --- Private helpers ---

    @staticmethod
    def _serialize_split_strategy(strategy: SplitStrategySchema) -> dict:
        """Convert SplitStrategySchema to a JSON-serializable dict for storage."""
        payload: dict = {"type": strategy.type}
        if strategy.type == "equal":
            # participant_ids=None means all members; a non-None list means a subset
            if strategy.participant_ids is not None:
                payload["participant_ids"] = strategy.participant_ids
            return payload
        if strategy.type == "percentage" and strategy.percentages is not None:
            payload["percentages"] = strategy.percentages
            return payload
        if strategy.type == "exact" and strategy.amounts is not None:
            payload["amounts"] = strategy.amounts
            return payload
        raise ValueError(f"Cannot serialize split strategy: type='{strategy.type}' with missing required data")

    @staticmethod
    def _deserialize_split_strategy(data: dict) -> SplitStrategySchema:
        """Convert a stored JSON dict back to a SplitStrategySchema."""
        return SplitStrategySchema(
            type=data["type"],
            participant_ids=data.get("participant_ids"),
            percentages=data.get("percentages"),
            amounts=data.get("amounts"),
        )

    def _to_schema(self, model: RecurringGroupExpenseModel) -> RecurringGroupExpenseResponse:
        """Convert an ORM model to a RecurringGroupExpenseResponse schema."""
        return RecurringGroupExpenseResponse(
            id=model.id,
            group_id=model.group_id,
            description=model.description,
            amount=model.amount,
            category=model.category,
            payer_id=model.payer_id,
            payment_type=model.payment_type,
            split_strategy=self._deserialize_split_strategy(model.split_strategy),
            start_year=model.start_year,
            start_month=model.start_month,
            active=model.active,
            currency=getattr(model, "currency", "ARS") or "ARS",
        )


class DueDateRepository:
    """CRUD de vencimientos recurrentes."""

    def __init__(self, session: Session):
        self.session = session

    @staticmethod
    def _to_response(model: DueDateModel) -> DueDateResponse:
        return DueDateResponse(
            id=model.id,
            group_id=model.group_id,
            label=model.label,
            category_name=model.category_name,
            day_of_month=model.day_of_month,
            every_n_months=model.every_n_months,
            anchor_year=model.anchor_year,
            anchor_month=model.anchor_month,
            notify_days_before=model.notify_days_before,
            active=model.active,
        )

    def create(self, group_id: int, created_by_member_id: int, data: DueDateCreate) -> DueDateResponse:
        """Crear un vencimiento en un grupo."""
        model = DueDateModel(
            group_id=group_id,
            created_by_member_id=created_by_member_id,
            label=data.label,
            category_name=data.category_name,
            day_of_month=data.day_of_month,
            every_n_months=data.every_n_months,
            anchor_year=data.anchor_year,
            anchor_month=data.anchor_month,
            notify_days_before=data.notify_days_before,
            active=True,
        )
        self.session.add(model)
        self.session.commit()
        self.session.refresh(model)
        return self._to_response(model)

    def list_for_group(self, group_id: int) -> List[DueDateResponse]:
        """Todos los vencimientos de un grupo, activos o no."""
        rows = self.session.query(DueDateModel).filter(DueDateModel.group_id == group_id).all()
        return [self._to_response(r) for r in rows]

    def list_active(self) -> List[DueDateModel]:
        """Los vencimientos activos de todos los grupos — lo que recorre el job."""
        return self.session.query(DueDateModel).filter(DueDateModel.active.is_(True)).all()

    def get(self, due_date_id: int) -> Optional[DueDateModel]:
        """Un vencimiento por id, o None."""
        return self.session.query(DueDateModel).filter(DueDateModel.id == due_date_id).first()

    def update(self, due_date_id: int, data: DueDateUpdate) -> DueDateResponse:
        """Update parcial: solo se escriben los campos presentes en el payload."""
        model = self.get(due_date_id)
        if model is None:
            raise ValueError(f"Due date {due_date_id} not found")
        for field, value in data.model_dump(exclude_unset=True, by_alias=False).items():
            setattr(model, field, value)
        self.session.commit()
        self.session.refresh(model)
        return self._to_response(model)

    def delete(self, due_date_id: int) -> None:
        """Borrar un vencimiento; sus recordatorios caen por cascada."""
        model = self.get(due_date_id)
        if model is not None:
            self.session.delete(model)
            self.session.commit()


class DueDateReminderRepository:
    """Reserva y libera el derecho a enviar un aviso concreto."""

    def __init__(self, session: Session):
        self.session = session

    def claim(self, due_date_id: int, member_id: int, due_on: date) -> bool:
        """Reservar el aviso. False si ya estaba reservado — o sea, ya se envió.

        El que decide es el UNIQUE de la base, no una consulta previa: dos procesos podrían
        leer "no existe" a la vez, pero solo uno puede insertar.
        """
        model = DueDateReminderModel(due_date_id=due_date_id, member_id=member_id, due_on=due_on)
        self.session.add(model)
        try:
            self.session.commit()
            return True
        except IntegrityError:
            self.session.rollback()
            return False

    def release(self, due_date_id: int, member_id: int, due_on: date) -> None:
        """Devolver la reserva cuando el envío falló, para que se reintente."""
        self.session.query(DueDateReminderModel).filter(
            DueDateReminderModel.due_date_id == due_date_id,
            DueDateReminderModel.member_id == member_id,
            DueDateReminderModel.due_on == due_on,
        ).delete()
        self.session.commit()


class SearchRepository:
    """Expense search across a set of groups. Matching mirrors `search_query.parse_query`."""

    def __init__(self, session: Session):
        self.session = session

    @staticmethod
    def _norm(column):
        return func.translate(func.lower(column), ACCENTS_FROM, ACCENTS_TO)

    @staticmethod
    def _like(term: str) -> str:
        escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        return f"%{escaped}%"

    def _receiver_matches(self, term: str):
        """The movement went to someone called like that: only its split says who received it."""
        receiver = aliased(MemberModel)
        key = cast(receiver.id, String)
        part = func.coalesce(  # pylint: disable=assignment-from-no-return
            ExpenseModel.split_strategy["amounts"].op("->>")(key),
            ExpenseModel.split_strategy["percentages"].op("->>")(key),
        )
        return exists().where(
            self._norm(receiver.name).like(self._like(term), escape="\\"),
            cast(part, Float) > 0,
            receiver.id != ExpenseModel.payer_id,
        )

    def _text_match(self, query: ParsedQuery, *columns):
        return and_(
            *[or_(*[self._norm(col).like(self._like(term), escape="\\") for col in columns]) for term in query.terms]
        )

    def search_expenses(self, group_ids: list[int], query: ParsedQuery, purchase_limit: int) -> list[tuple]:
        """Rows of (ExpenseModel, MonthlyShareModel, GroupModel, MemberModel), newest first.

        The cap is by *purchase*, not by row: all installments sharing `coalesce(parent_expense_id, id)`
        are one purchase, and so are all the months materialized from one recurring template (keyed
        by the negated template id so it cannot collide with an expense id). We first pick the
        `purchase_limit` purchases with the most recent occurrence, then bring back every row for
        those keys — which can be more than `purchase_limit` rows.
        """
        match = and_(
            *[
                or_(
                    self._norm(ExpenseModel.description).like(self._like(term), escape="\\"),
                    self._norm(MemberModel.name).like(self._like(term), escape="\\"),
                    ExpenseModel.category.in_(movement_categories(term)),
                    and_(ExpenseModel.category.in_(MOVEMENT_CATEGORIES), self._receiver_matches(term)),
                )
                for term in query.terms
            ]
        )
        if query.amount is not None:
            installments = func.coalesce(ExpenseModel.installments, 1)  # pylint: disable=assignment-from-no-return
            match = or_(
                match,
                func.abs(ExpenseModel.amount - query.amount) < 0.005,
                # a credit purchase also matches by its total (the row stores one cuota)
                and_(installments > 1, func.abs(ExpenseModel.amount * installments - query.amount) < 0.005),
            )

        purchase_key = case(
            (ExpenseModel.recurring_template_id.is_not(None), -ExpenseModel.recurring_template_id),
            else_=func.coalesce(ExpenseModel.parent_expense_id, ExpenseModel.id),
        )
        scoped = (
            self.session.query(ExpenseModel, MonthlyShareModel, GroupModel, MemberModel)
            .join(MonthlyShareModel, ExpenseModel.monthly_share_id == MonthlyShareModel.id)
            .join(GroupModel, ExpenseModel.group_id == GroupModel.id)
            .join(MemberModel, ExpenseModel.payer_id == MemberModel.id)
            .filter(ExpenseModel.group_id.in_(group_ids))
        )
        base = scoped.filter(match)

        keys = [
            row.key
            for row in base.with_entities(
                purchase_key.label("key"),
                func.max(ExpenseModel.date).label("key_date"),
                func.max(ExpenseModel.id).label("key_id"),
            ).group_by(purchase_key)
            # Cuotas of a credit purchase share its date, so max == min there; a recurring
            # template ranks by its latest occurrence.
            .order_by(func.max(ExpenseModel.date).desc(), func.max(ExpenseModel.id).desc()).limit(purchase_limit).all()
        ]
        if not keys:
            return []

        # Every cuota of a matched purchase, even one whose own row does not match (a total-amount
        # match, or a last cuota that absorbed the rounding).
        return scoped.filter(purchase_key.in_(keys)).order_by(ExpenseModel.date.desc(), ExpenseModel.id.desc()).all()

    def search_personal_fixed(
        self, personal_group_id: int, owner_name: str, query: ParsedQuery, limit: int
    ) -> list[RecurringPersonalExpenseInstanceModel]:
        """Personal fixed-expense months. The owner's name counts as the payer.

        Capped by *template*: `limit` templates with the most recent matching month, then every
        month of those templates (like the installments of a purchase in `search_expenses`).
        """
        match = self._owner_aware_match(
            owner_name,
            query,
            RecurringPersonalExpenseInstanceModel.label,
            RecurringPersonalExpenseInstanceModel.amount,
        )
        instance = RecurringPersonalExpenseInstanceModel
        in_group = instance.personal_group_id == personal_group_id
        period = instance.year * 100 + instance.month
        keys = [
            row.key
            for row in self.session.query(instance.recurring_expense_id.label("key"))
            .filter(in_group, match)
            .group_by(instance.recurring_expense_id)
            .order_by(func.max(period).desc(), func.max(instance.id).desc())
            .limit(limit)
            .all()
        ]
        if not keys:
            return []
        return (
            self.session.query(instance)
            .filter(in_group, instance.recurring_expense_id.in_(keys))
            .order_by(instance.year.desc(), instance.month.desc(), instance.id.desc())
            .all()
        )

    def search_incomes(
        self, personal_group_id: int, owner_name: str, query: ParsedQuery, limit: int
    ) -> list[IncomeInstanceModel]:
        """Income months (recurring snapshots and one-offs). The owner's name counts as the payer.

        Capped like `search_personal_fixed`: every month of a recurring income is one key; a
        one-off is its own key (its negated id, so it cannot collide with a template id).
        """
        income = IncomeInstanceModel
        match = self._owner_aware_match(owner_name, query, income.label, income.amount)
        in_group = income.personal_group_id == personal_group_id
        period = income.year * 100 + income.month
        key = case((income.recurring_income_id.is_not(None), income.recurring_income_id), else_=-income.id)
        keys = [
            row.key
            for row in self.session.query(key.label("key"))
            .filter(in_group, match)
            .group_by(key)
            .order_by(func.max(period).desc(), func.max(income.id).desc())
            .limit(limit)
            .all()
        ]
        if not keys:
            return []
        return (
            self.session.query(income)
            .filter(in_group, key.in_(keys))
            .order_by(income.year.desc(), income.month.desc(), income.id.desc())
            .all()
        )

    def _owner_aware_match(self, owner_name: str, query: ParsedQuery, label_col, amount_col):
        """Match on `label_col` for rows that belong to `owner_name` and have no payer of their own:
        a term that is part of the owner's name matches every row, like a payer would (all terms
        being the owner's name matches them all). A numeric query also matches the exact amount."""
        owner = normalize_python(owner_name)
        terms = tuple(t for t in query.terms if t not in owner)
        match = self._text_match(ParsedQuery(terms=terms, amount=None), label_col) if terms else true()
        if query.amount is not None:
            match = or_(match, func.abs(amount_col - query.amount) < 0.005)
        return match


class ExpenseDraftRepository:
    """Borradores de gasto de carga rápida, siempre acotados a su dueño."""

    def __init__(self, session: Session):
        self.session = session

    def add(self, model: ExpenseDraftModel) -> ExpenseDraftModel:
        """Insert (flush only; the caller commits)."""
        self.session.add(model)
        self.session.flush()
        return model

    def get_owned(self, draft_id: int, member_id: int) -> Optional[ExpenseDraftModel]:
        """The draft, or None when it does not exist or belongs to someone else."""
        return (
            self.session.query(ExpenseDraftModel)
            .filter(ExpenseDraftModel.id == draft_id, ExpenseDraftModel.member_id == member_id)
            .first()
        )

    def get_owned_for_update(self, draft_id: int, member_id: int) -> Optional[ExpenseDraftModel]:
        """Same as get_owned but locks the row, so two confirms take turns.

        `populate_existing`: a draft already loaded in this session would keep the status it had
        before waiting for the lock, and the second confirm would create the expense again.
        """
        return (
            self.session.query(ExpenseDraftModel)
            .filter(ExpenseDraftModel.id == draft_id, ExpenseDraftModel.member_id == member_id)
            .with_for_update()
            .populate_existing()
            .first()
        )

    def list_pending(self, member_id: int) -> list[ExpenseDraftModel]:
        """Pending drafts, oldest first."""
        return (
            self.session.query(ExpenseDraftModel)
            .filter(ExpenseDraftModel.member_id == member_id, ExpenseDraftModel.status == "pending")
            .order_by(ExpenseDraftModel.created_at, ExpenseDraftModel.id)
            .all()
        )

    def commit(self) -> None:
        """Commit the session."""
        self.session.commit()


class ShortcutTokenRepository:
    """Tokens del atajo: opacos, hasheados, uno activo por miembro."""

    def __init__(self, session: Session):
        self.session = session

    def get_active(self, member_id: int) -> Optional[ShortcutTokenModel]:
        """The member's current token, if any."""
        return (
            self.session.query(ShortcutTokenModel)
            .filter(ShortcutTokenModel.member_id == member_id, ShortcutTokenModel.revoked_at.is_(None))
            .first()
        )

    def find_active_by_hash(self, token_hash: str) -> Optional[ShortcutTokenModel]:
        """Resolve a presented token (already hashed) to its row; revoked tokens never match."""
        return (
            self.session.query(ShortcutTokenModel)
            .filter(ShortcutTokenModel.token_hash == token_hash, ShortcutTokenModel.revoked_at.is_(None))
            .first()
        )

    def revoke_all(self, member_id: int) -> None:
        """Revoke every active token of the member (regenerating revokes the old one)."""
        self.session.query(ShortcutTokenModel).filter(
            ShortcutTokenModel.member_id == member_id, ShortcutTokenModel.revoked_at.is_(None)
        ).update({ShortcutTokenModel.revoked_at: datetime.utcnow()}, synchronize_session=False)

    def add(self, model: ShortcutTokenModel) -> None:
        """Insert (flush only; the caller commits)."""
        self.session.add(model)
        self.session.flush()

    def touch(self, model: ShortcutTokenModel) -> None:
        """Record that the token was just used."""
        model.last_used_at = datetime.utcnow()

    def commit(self) -> None:
        """Commit the session."""
        self.session.commit()
