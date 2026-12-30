"""ORM adapter"""

from datetime import date, datetime
from typing import List, Optional

from sqlalchemy import (
    JSON,
    CheckConstraint,
    Date,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    column_property,
    mapped_column,
    relationship,
)

from template.domain.models.enums import (
    InvitationChannel,
    InvitationStatus,
    NotificationType,
    PaymentType,
)


class Base(DeclarativeBase):
    pass


class MemberModel(Base):
    __tablename__ = "members"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    telephone: Mapped[str | None] = mapped_column(String(20), nullable=True)
    email: Mapped[str | None] = mapped_column(String(255), unique=True, nullable=True)
    hashed_password: Mapped[str | None] = mapped_column(String(255), nullable=True)
    phone_verified_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    notification_preference: Mapped[NotificationType] = mapped_column(
        # Python-side default only (no server_default), so changing it needs no migration.
        # EMAIL since WhatsApp went paid: a new member hears about expenses unless they opt out.
        Enum(NotificationType),
        default=NotificationType.EMAIL,
    )
    last_wpp_chat_datetime: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    expenses: Mapped[list["ExpenseModel"]] = relationship(back_populates="payer")


class GroupModel(Base):
    __tablename__ = "groups"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(20), default="active")
    group_type: Mapped[str] = mapped_column(String(20), default="regular")
    owner_member_id: Mapped[Optional[int]] = mapped_column(ForeignKey("members.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        Index(
            "uq_one_personal_group_per_owner",
            "owner_member_id",
            unique=True,
            postgresql_where=text("group_type = 'personal'"),
        ),
    )

    memberships: Mapped[list["GroupMembershipModel"]] = relationship(
        back_populates="group", cascade="all, delete-orphan"
    )


class GroupMembershipModel(Base):
    __tablename__ = "group_memberships"

    id: Mapped[int] = mapped_column(primary_key=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("groups.id", ondelete="CASCADE"))
    member_id: Mapped[int] = mapped_column(ForeignKey("members.id", ondelete="CASCADE"))
    joined_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    # Archiving is per member: set here rather than on the group, so one member can put a
    # group away while everyone else keeps using it.
    archived_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    __table_args__ = (UniqueConstraint("group_id", "member_id", name="uq_group_member"),)

    group: Mapped["GroupModel"] = relationship(back_populates="memberships")
    member: Mapped["MemberModel"] = relationship()


class PushSubscriptionModel(Base):
    """One browser's push registration.

    A member can hold several — phone plus laptop is normal — which is why this is a table
    rather than a column on members.
    """

    __tablename__ = "push_subscriptions"

    id: Mapped[int] = mapped_column(primary_key=True)
    member_id: Mapped[int] = mapped_column(ForeignKey("members.id", ondelete="CASCADE"))
    # The push service URL identifies the device; browsers re-send the same one, so it is
    # unique and re-subscribing updates rather than duplicating.
    endpoint: Mapped[str] = mapped_column(Text, unique=True)
    p256dh: Mapped[str] = mapped_column(String(255))
    auth: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    last_used_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    member: Mapped["MemberModel"] = relationship()


class MonthlyShareModel(Base):
    __tablename__ = "monthly_shares"
    # Created by migration m7 on every alembic-managed database; declared here so create_all
    # databases (CI, tests) have it too — get_monthly_share_for_update's ON CONFLICT needs it.
    __table_args__ = (UniqueConstraint("group_id", "year", "month", name="uq_monthly_shares_group_year_month"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("groups.id"), default=1)
    year: Mapped[int] = mapped_column(Integer)
    month: Mapped[int] = mapped_column(Integer)
    is_settled: Mapped[bool] = mapped_column(default=False)
    balances: Mapped[dict] = mapped_column(JSON)
    expenses: Mapped[list["ExpenseModel"]] = relationship(back_populates="monthly_share")
    group: Mapped["GroupModel"] = relationship()


class ExpenseModel(Base):
    __tablename__ = "expenses"

    id: Mapped[int] = mapped_column(primary_key=True)
    description: Mapped[str] = mapped_column(String(255))
    amount: Mapped[float] = mapped_column(Float())
    date: Mapped[Date] = mapped_column(Date())
    category: Mapped[str] = mapped_column(String(50))
    payer_id: Mapped[int] = mapped_column(ForeignKey("members.id"))
    payment_type: Mapped[PaymentType] = mapped_column(Enum(PaymentType))
    installments: Mapped[int] = mapped_column(Integer, default=1)
    installment_no: Mapped[int] = mapped_column(Integer, default=1)
    split_strategy: Mapped[dict] = mapped_column(JSON)
    monthly_share_id: Mapped[int] = mapped_column(ForeignKey("monthly_shares.id"))
    group_id: Mapped[int] = mapped_column(ForeignKey("groups.id"), default=1)
    group: Mapped["GroupModel"] = relationship()
    parent_expense_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("expenses.id", ondelete="CASCADE"), nullable=True
    )
    recurring_template_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("recurring_group_expenses.id", ondelete="SET NULL"), nullable=True
    )

    currency: Mapped[str] = mapped_column(String, default="ARS", server_default="ARS")

    payer: Mapped[MemberModel] = relationship(back_populates="expenses")
    monthly_share: Mapped[MonthlyShareModel] = relationship(back_populates="expenses")
    parent_expense: Mapped[Optional["ExpenseModel"]] = relationship(
        "ExpenseModel", remote_side=[id], back_populates="child_expenses"
    )
    child_expenses: Mapped[List["ExpenseModel"]] = relationship(
        "ExpenseModel", back_populates="parent_expense", cascade="all, delete-orphan"
    )


class ChatSessionModel(Base):
    """Persists per-user chatbot state, replacing the in-memory estado_actual dict."""

    __tablename__ = "chat_sessions"

    telephone: Mapped[str] = mapped_column(String(20), primary_key=True)
    estado: Mapped[str] = mapped_column(String(50), default="inicial")
    expense_data: Mapped[dict] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class ProcessedMessageModel(Base):
    """Tracks processed WhatsApp message IDs to prevent duplicate handling on webhook retries."""

    __tablename__ = "processed_wpp_messages"

    message_id: Mapped[str] = mapped_column(Text, primary_key=True)
    processed_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class InvitationModel(Base):
    """Tracks group invitations sent via email, phone, or shareable link."""

    __tablename__ = "group_invitations"

    id: Mapped[int] = mapped_column(primary_key=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("groups.id", ondelete="CASCADE"))
    inviter_id: Mapped[int] = mapped_column(ForeignKey("members.id"))
    invitee_member_id: Mapped[Optional[int]] = mapped_column(ForeignKey("members.id"), nullable=True)
    channel: Mapped[InvitationChannel] = mapped_column(Enum(InvitationChannel))
    target: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    token: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    status: Mapped[InvitationStatus] = mapped_column(Enum(InvitationStatus), default=InvitationStatus.PENDING)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    accepted_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    accepted_by_member_id: Mapped[Optional[int]] = mapped_column(ForeignKey("members.id"), nullable=True)

    group: Mapped["GroupModel"] = relationship(foreign_keys=[group_id])
    inviter: Mapped["MemberModel"] = relationship(foreign_keys=[inviter_id])
    invitee: Mapped[Optional["MemberModel"]] = relationship(foreign_keys=[invitee_member_id])


class GroupJoinLinkModel(Base):
    """Stores reusable shareable links for joining a group."""

    __tablename__ = "group_join_links"

    group_id: Mapped[int] = mapped_column(ForeignKey("groups.id", ondelete="CASCADE"), primary_key=True)
    token: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    created_by_member_id: Mapped[int] = mapped_column(ForeignKey("members.id"))

    group: Mapped["GroupModel"] = relationship()
    created_by: Mapped["MemberModel"] = relationship()


class RecurringIncomeModel(Base):
    __tablename__ = "recurring_incomes"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_member_id: Mapped[int] = mapped_column(ForeignKey("members.id"))
    personal_group_id: Mapped[int] = mapped_column(ForeignKey("groups.id"))
    label: Mapped[str] = mapped_column(String(255))
    amount: Mapped[float] = mapped_column(Float())
    active: Mapped[bool] = mapped_column(default=True)
    start_year: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    start_month: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    currency: Mapped[str] = mapped_column(String, default="ARS", server_default="ARS")

    owner: Mapped["MemberModel"] = relationship(foreign_keys=[owner_member_id])
    personal_group: Mapped["GroupModel"] = relationship(foreign_keys=[personal_group_id])


class IncomeInstanceModel(Base):
    __tablename__ = "income_instances"

    id: Mapped[int] = mapped_column(primary_key=True)
    personal_group_id: Mapped[int] = mapped_column(ForeignKey("groups.id"))
    owner_member_id: Mapped[int] = mapped_column(ForeignKey("members.id"))
    year: Mapped[int] = mapped_column(Integer)
    month: Mapped[int] = mapped_column(Integer)
    source: Mapped[str] = mapped_column(String(20))
    recurring_income_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("recurring_incomes.id", ondelete="SET NULL"), nullable=True
    )
    label: Mapped[str] = mapped_column(String(255))
    amount: Mapped[float] = mapped_column(Float())
    currency: Mapped[str] = mapped_column(String, default="ARS", server_default="ARS")
    # Day it came in. Only one-off incomes have one; NULL = unknown (or recurring). Always inside (year, month).
    income_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        # Idempotency: one snapshot per recurring template per month
        Index(
            "uq_income_instance_recurring_per_month",
            "personal_group_id",
            "year",
            "month",
            "recurring_income_id",
            unique=True,
            postgresql_where=text("source = 'recurring'"),
        ),
        # Covering index for ledger queries
        Index("ix_income_instances_group_period", "personal_group_id", "year", "month"),
        # Enforce that recurring source has a recurring_income_id
        CheckConstraint(
            "source != 'recurring' OR recurring_income_id IS NOT NULL",
            name="ck_income_instance_recurring_has_id",
        ),
        # Enforce valid source values
        CheckConstraint("source IN ('recurring', 'variable')", name="ck_income_instance_source"),
    )

    personal_group: Mapped["GroupModel"] = relationship(foreign_keys=[personal_group_id])
    owner: Mapped["MemberModel"] = relationship(foreign_keys=[owner_member_id])
    recurring_income: Mapped[Optional["RecurringIncomeModel"]] = relationship()


class RecurringPersonalExpenseModel(Base):
    __tablename__ = "recurring_personal_expenses"

    id: Mapped[int] = mapped_column(primary_key=True)
    personal_group_id: Mapped[int] = mapped_column(ForeignKey("groups.id"))
    owner_member_id: Mapped[int] = mapped_column(ForeignKey("members.id"))
    label: Mapped[str] = mapped_column(String(255))
    amount: Mapped[float] = mapped_column(Float())
    currency: Mapped[str] = mapped_column(String, default="ARS", server_default="ARS")
    category_name: Mapped[str] = mapped_column(String(50))
    active: Mapped[bool] = mapped_column(default=True)
    start_year: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    start_month: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    personal_group: Mapped["GroupModel"] = relationship(foreign_keys=[personal_group_id])
    owner: Mapped["MemberModel"] = relationship(foreign_keys=[owner_member_id])


class RecurringPersonalExpenseInstanceModel(Base):
    __tablename__ = "recurring_personal_expense_instances"

    id: Mapped[int] = mapped_column(primary_key=True)
    personal_group_id: Mapped[int] = mapped_column(ForeignKey("groups.id"))
    recurring_expense_id: Mapped[int] = mapped_column(ForeignKey("recurring_personal_expenses.id", ondelete="CASCADE"))
    year: Mapped[int] = mapped_column(Integer)
    month: Mapped[int] = mapped_column(Integer)
    label: Mapped[str] = mapped_column(String(255))
    amount: Mapped[float] = mapped_column(Float())
    currency: Mapped[str] = mapped_column(String, default="ARS", server_default="ARS")
    category_name: Mapped[str] = mapped_column(String(50))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        # Idempotency guard: one snapshot per recurring expense per month
        Index(
            "uq_recurring_expense_instance_per_month",
            "personal_group_id",
            "recurring_expense_id",
            "year",
            "month",
            unique=True,
        ),
        # Covering index for ledger queries
        Index("ix_recurring_expense_instances_group_period", "personal_group_id", "year", "month"),
        CheckConstraint("amount > 0", name="ck_recurring_expense_instance_amount"),
    )

    personal_group: Mapped["GroupModel"] = relationship(foreign_keys=[personal_group_id])
    recurring_expense: Mapped["RecurringPersonalExpenseModel"] = relationship()


class RecurringGroupExpenseModel(Base):
    __tablename__ = "recurring_group_expenses"

    id: Mapped[int] = mapped_column(primary_key=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("groups.id", ondelete="CASCADE"))
    description: Mapped[str] = mapped_column(String(255))
    amount: Mapped[float] = mapped_column(Float())
    currency: Mapped[str] = mapped_column(String, default="ARS", server_default="ARS")
    category: Mapped[str] = mapped_column(String(50))
    payer_id: Mapped[int] = mapped_column(ForeignKey("members.id"))
    payment_type: Mapped[PaymentType] = mapped_column(Enum(PaymentType, native_enum=False))
    split_strategy: Mapped[dict] = mapped_column(JSON)
    start_year: Mapped[int] = mapped_column(Integer)
    start_month: Mapped[int] = mapped_column(Integer)
    active: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    group: Mapped["GroupModel"] = relationship(foreign_keys=[group_id])
    payer: Mapped["MemberModel"] = relationship(foreign_keys=[payer_id])


class RecurringGroupExpenseInstanceModel(Base):
    """Idempotency guard for group recurring expense generation.

    This table acts as a pure idempotency guard — it records that a recurring template
    has already been processed for a given (group, year, month) period.  There are no
    snapshot columns here because the actual expense data lives in the ExpenseModel rows
    tagged with recurring_template_id.  This is intentionally different from the personal
    pattern (RecurringPersonalExpenseInstanceModel), which stores a denormalised snapshot
    of the expense for ledger display without needing to join expenses.
    """

    __tablename__ = "recurring_group_expense_instances"

    id: Mapped[int] = mapped_column(primary_key=True)
    recurring_expense_id: Mapped[int] = mapped_column(ForeignKey("recurring_group_expenses.id", ondelete="CASCADE"))
    group_id: Mapped[int] = mapped_column(ForeignKey("groups.id", ondelete="CASCADE"))
    year: Mapped[int] = mapped_column(Integer)
    month: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        # Idempotency guard: one instance per recurring template per group per month
        UniqueConstraint(
            "group_id",
            "recurring_expense_id",
            "year",
            "month",
            name="uq_recurring_group_expense_instance",
        ),
        # Covering index for period queries
        Index("ix_recurring_group_expense_instances_group_period", "group_id", "year", "month"),
    )

    recurring_expense: Mapped["RecurringGroupExpenseModel"] = relationship()
    group: Mapped["GroupModel"] = relationship(foreign_keys=[group_id])


class DueDateModel(Base):
    """Un vencimiento recurrente: la luz, el alquiler, Netflix."""

    __tablename__ = "due_dates"

    id: Mapped[int] = mapped_column(primary_key=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("groups.id", ondelete="CASCADE"))
    created_by_member_id: Mapped[int] = mapped_column(ForeignKey("members.id"))
    label: Mapped[str] = mapped_column(String(255))
    category_name: Mapped[str] = mapped_column(String(50), default="servicios")
    day_of_month: Mapped[int] = mapped_column(Integer)
    every_n_months: Mapped[int] = mapped_column(Integer, default=1)
    anchor_year: Mapped[int] = mapped_column(Integer)
    anchor_month: Mapped[int] = mapped_column(Integer)
    notify_days_before: Mapped[int] = mapped_column(Integer, default=3)
    active: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    group: Mapped["GroupModel"] = relationship(foreign_keys=[group_id])


class DueDateReminderModel(Base):
    """Un aviso ya enviado.

    El UNIQUE es el mecanismo de seguridad del feature, no un log: es lo que hace que correr
    el job de más no pueda duplicar un aviso, y por eso el disparador puede cambiar sin tocar
    la lógica.
    """

    __tablename__ = "due_date_reminders"
    __table_args__ = (UniqueConstraint("due_date_id", "member_id", "due_on", name="uq_due_date_reminder"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    due_date_id: Mapped[int] = mapped_column(ForeignKey("due_dates.id", ondelete="CASCADE"))
    member_id: Mapped[int] = mapped_column(ForeignKey("members.id", ondelete="CASCADE"))
    due_on: Mapped[date] = mapped_column(Date)
    sent_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class ExpenseDraftModel(Base):
    """Un gasto leído de una captura o foto, a la espera de que la persona lo confirme."""

    __tablename__ = "expense_drafts"
    __table_args__ = (Index("ix_expense_drafts_member_status", "member_id", "status"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    member_id: Mapped[int] = mapped_column(ForeignKey("members.id", ondelete="CASCADE"))
    status: Mapped[str] = mapped_column(String(20), default="pending", server_default="pending")
    amount: Mapped[Optional[float]] = mapped_column(Float(), nullable=True)
    description: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    category: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    expense_date: Mapped[Optional[date]] = mapped_column(Date(), nullable=True)
    payment_type: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    installments: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    currency: Mapped[Optional[str]] = mapped_column(String(3), nullable=True)
    confidence: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    suggested_group_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("groups.id", ondelete="SET NULL"), nullable=True
    )
    # Deferred: listing and the pending push read every pending draft, and only the image
    # endpoint needs the bytes. `has_image` answers from SQL without loading them.
    image: Mapped[Optional[bytes]] = mapped_column(LargeBinary, nullable=True, deferred=True)
    image_mime: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    has_image: Mapped[bool] = column_property(image.isnot(None))
    expense_id: Mapped[Optional[int]] = mapped_column(ForeignKey("expenses.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    resolved_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)


class ShortcutTokenModel(Base):
    """Token opaco del atajo de iOS. Solo se guarda el hash; uno activo por miembro."""

    __tablename__ = "shortcut_tokens"

    id: Mapped[int] = mapped_column(primary_key=True)
    member_id: Mapped[int] = mapped_column(ForeignKey("members.id", ondelete="CASCADE"))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    prefix: Mapped[str] = mapped_column(String(12))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    last_used_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
