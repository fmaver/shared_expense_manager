"""Unit tests for PersonalLedgerService."""

from datetime import date
from unittest.mock import MagicMock, call, patch

import pytest

from template.domain.models.category import Category
from template.domain.models.group import Group, GroupStatus, GroupType
from template.domain.models.income import IncomeInstance
from template.service_layer.personal_ledger_service import PersonalLedgerService

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_personal_group(group_id=99):
    return Group(
        id=group_id,
        name="Personal",
        status=GroupStatus.ACTIVE,
        group_type=GroupType.PERSONAL,
        owner_member_id=1,
    )


def _make_regular_group(group_id=1):
    return Group(id=group_id, name="Shared", status=GroupStatus.ACTIVE, group_type=GroupType.REGULAR)


def _make_income_instance(amount: float, group_id: int = 99, member_id: int = 1) -> IncomeInstance:
    return IncomeInstance(
        id=1,
        personal_group_id=group_id,
        owner_member_id=member_id,
        year=2025,
        month=6,
        source="recurring",
        label="Sueldo",
        amount=amount,
    )


def _make_mock_expense(
    expense_id,
    amount,
    payer_id,
    category_name,
    owner_share=None,
    all_member_ids=None,
):
    """Build a mock Expense with a mock split strategy."""
    mock_expense = MagicMock()
    mock_expense.id = expense_id
    mock_expense.description = f"Expense {expense_id}"
    mock_expense.amount = amount
    mock_expense.payer_id = payer_id
    mock_expense.date = date(2025, 6, 15)
    mock_expense.category = MagicMock()
    mock_expense.category.name = category_name
    mock_expense.payment_type = "debit"
    mock_expense.installments = 1
    mock_expense.installment_no = 1
    mock_expense.parent_expense_id = None

    if owner_share is not None and all_member_ids is not None:
        shares_dict = {mid: (owner_share if mid == 1 else amount - owner_share) for mid in all_member_ids}
        mock_expense.split_strategy = MagicMock()
        mock_expense.split_strategy.calculate_shares.return_value = shares_dict
    return mock_expense


def _build_service(
    personal_group=None,
    other_groups=None,
    income_instances=None,
    personal_share=None,
    other_shares=None,  # dict: group_id → share or None
    members_per_group=None,  # dict: group_id → list of member mocks
):
    """Create a PersonalLedgerService with all deps mocked."""
    if personal_group is None:
        personal_group = _make_personal_group()
    if other_groups is None:
        other_groups = []
    if income_instances is None:
        income_instances = []
    if other_shares is None:
        other_shares = {}
    if members_per_group is None:
        members_per_group = {}

    group_service = MagicMock()
    group_service.get_or_create_personal_group.return_value = personal_group

    group_repo = MagicMock()
    group_repo.list_for_member.return_value = other_groups

    def _list_members(gid):
        members = members_per_group.get(gid, [])
        return members

    group_repo.list_members.side_effect = _list_members

    expense_repo = MagicMock()
    expense_repo.get_open_monthly_shares.return_value = []
    expense_repo.get_monthly_share.side_effect = lambda year, month, group_id: (
        personal_share if group_id == personal_group.id else other_shares.get(group_id)
    )

    income_repo = MagicMock()
    income_repo.list_instances_for_month.return_value = income_instances
    income_repo.list_recurring.return_value = []  # no recurring templates by default

    recurring_expense_repo = MagicMock()
    recurring_expense_repo.list_for_group.return_value = []  # no recurring expense templates by default
    recurring_expense_repo.list_instances_for_month.return_value = []

    svc = PersonalLedgerService(
        group_service=group_service,
        group_repo=group_repo,
        expense_repo=expense_repo,
        income_repo=income_repo,
        recurring_expense_repo=recurring_expense_repo,
    )
    return svc, group_service, group_repo, expense_repo, income_repo


# ---------------------------------------------------------------------------
# Test 1: Empty ledger
# ---------------------------------------------------------------------------


def test_empty_ledger_all_zeros():
    """No income, no expenses, no other groups → all zeros, no mirrored shares."""
    svc, *_ = _build_service()
    ledger = svc.get_ledger(owner_member_id=1, year=2025, month=6)

    assert ledger.total_income == 0.0
    assert ledger.total_personal_expenses == 0.0
    assert ledger.total_shares_pending == 0.0
    assert ledger.total_shares_realized == 0.0
    assert ledger.projected_balance == 0.0
    assert ledger.realized_balance == 0.0
    assert ledger.pending_settlements_total == 0.0
    assert ledger.mirrored_shares == []
    assert ledger.total_paid_as_payer_unsettled == 0.0
    assert ledger.current_balance == 0.0


# ---------------------------------------------------------------------------
# Test 2: Income appears
# ---------------------------------------------------------------------------


def test_income_appears_in_ledger():
    """One recurring income instance → total_income populated, projected_balance positive."""
    instance = _make_income_instance(amount=1500.0)
    svc, *_ = _build_service(income_instances=[instance])
    ledger = svc.get_ledger(owner_member_id=1, year=2025, month=6)

    assert ledger.total_income == 1500.0
    assert ledger.projected_balance == 1500.0
    assert len(ledger.incomes) == 1
    assert ledger.incomes[0].amount == 1500.0


# ---------------------------------------------------------------------------
# Test 3: Mirrored share pending
# ---------------------------------------------------------------------------


def test_mirrored_share_pending():
    """Owner in a 2-member shared group, expense $200 split equally, month unsettled → pending."""
    shared_group = _make_regular_group(group_id=2)
    expense = _make_mock_expense(
        expense_id=10,
        amount=200.0,
        payer_id=2,
        category_name="salidas",
        owner_share=100.0,
        all_member_ids=[1, 2],
    )
    mock_share = MagicMock()
    mock_share.expenses = [expense]
    mock_share.is_settled = False
    # Owner didn't pay, owes $100 → net balance = -100 (debtor)
    mock_share.balances = {"1": -100.0, "2": 100.0}

    # Build member mocks
    owner_member = MagicMock()
    owner_member.id = 1
    owner_member.name = "Owner"
    other_member = MagicMock()
    other_member.id = 2
    other_member.name = "Other"

    svc, *_ = _build_service(
        other_groups=[shared_group],
        other_shares={2: mock_share},
        members_per_group={2: [owner_member, other_member]},
    )
    ledger = svc.get_ledger(owner_member_id=1, year=2025, month=6)

    assert len(ledger.mirrored_shares) == 1
    item = ledger.mirrored_shares[0]
    assert item.share_amount == 100.0
    assert item.status == "pending"
    assert item.source_group_id == 2
    assert item.payer_name == "Other"
    assert ledger.total_shares_pending == 100.0
    assert ledger.total_shares_realized == 0.0
    assert ledger.projected_balance == -100.0
    assert ledger.total_paid_as_payer_unsettled == 0.0  # owner didn't pay
    assert ledger.current_balance == 0.0  # 0 - 0 - 0 = 0


# ---------------------------------------------------------------------------
# Test 4: Mirrored share realized
# ---------------------------------------------------------------------------


def test_mirrored_share_realized():
    """Same but source month is_settled=True → status=='realized', realized_balance decreases."""
    shared_group = _make_regular_group(group_id=2)
    expense = _make_mock_expense(
        expense_id=10,
        amount=200.0,
        payer_id=2,
        category_name="salidas",
        owner_share=100.0,
        all_member_ids=[1, 2],
    )
    mock_share = MagicMock()
    mock_share.expenses = [expense]
    mock_share.is_settled = True
    # Settled — balance is ~0 after settlement; doesn't affect pending_settlements_total
    mock_share.balances = {"1": -100.0, "2": 100.0}

    owner_member = MagicMock()
    owner_member.id = 1
    owner_member.name = "Owner"
    other_member = MagicMock()
    other_member.id = 2
    other_member.name = "Other"

    svc, *_ = _build_service(
        other_groups=[shared_group],
        other_shares={2: mock_share},
        members_per_group={2: [owner_member, other_member]},
    )
    ledger = svc.get_ledger(owner_member_id=1, year=2025, month=6)

    assert len(ledger.mirrored_shares) == 1
    item = ledger.mirrored_shares[0]
    assert item.share_amount == 100.0
    assert item.status == "realized"
    assert ledger.total_shares_pending == 0.0
    assert ledger.total_shares_realized == 100.0
    assert ledger.realized_balance == -100.0


# ---------------------------------------------------------------------------
# Test 5: Owner's payer status irrelevant
# ---------------------------------------------------------------------------


def test_owner_payer_status_irrelevant():
    """Owner paid the $200 (payer_id=owner), share still = 100.0 (accrual)."""
    shared_group = _make_regular_group(group_id=2)
    # payer_id=1 (owner pays), but share is still 100
    expense = _make_mock_expense(
        expense_id=10,
        amount=200.0,
        payer_id=1,
        category_name="supermercado",
        owner_share=100.0,
        all_member_ids=[1, 2],
    )
    mock_share = MagicMock()
    mock_share.expenses = [expense]
    mock_share.is_settled = False
    # Owner paid $200, share = $100 → net balance = +100 (creditor, owed $100 by other)
    mock_share.balances = {"1": 100.0, "2": -100.0}

    owner_member = MagicMock()
    owner_member.id = 1
    owner_member.name = "Owner"
    other_member = MagicMock()
    other_member.id = 2
    other_member.name = "Other"

    svc, *_ = _build_service(
        other_groups=[shared_group],
        other_shares={2: mock_share},
        members_per_group={2: [owner_member, other_member]},
    )
    ledger = svc.get_ledger(owner_member_id=1, year=2025, month=6)

    assert len(ledger.mirrored_shares) == 1
    assert ledger.mirrored_shares[0].share_amount == 100.0
    assert ledger.mirrored_shares[0].payer_name == "Owner"
    assert ledger.total_paid_as_payer_unsettled == 200.0  # owner paid $200 upfront
    assert ledger.current_balance == -200.0  # 0 - 0 - 200 = -200
    assert ledger.projected_balance == -100.0  # -200 + 100 (net pending) = -100


# ---------------------------------------------------------------------------
# Test 6: Internal categories excluded
# ---------------------------------------------------------------------------


def test_internal_categories_excluded():
    """Expense with category 'balance' → NOT in mirrored shares."""
    shared_group = _make_regular_group(group_id=2)
    expense = _make_mock_expense(
        expense_id=10,
        amount=200.0,
        payer_id=2,
        category_name="balance",
        owner_share=100.0,
        all_member_ids=[1, 2],
    )
    mock_share = MagicMock()
    mock_share.expenses = [expense]
    mock_share.is_settled = False
    mock_share.balances = {"1": 0.0}

    owner_member = MagicMock()
    owner_member.id = 1
    other_member = MagicMock()
    other_member.id = 2

    svc, *_ = _build_service(
        other_groups=[shared_group],
        other_shares={2: mock_share},
        members_per_group={2: [owner_member, other_member]},
    )
    ledger = svc.get_ledger(owner_member_id=1, year=2025, month=6)

    assert ledger.mirrored_shares == []
    assert ledger.total_shares_pending == 0.0


# ---------------------------------------------------------------------------
# Test 7: Owner excluded from split
# ---------------------------------------------------------------------------


def test_owner_excluded_from_split():
    """EqualSplit with participant_ids=[2] (NOT owner) → owner_share=0, no mirrored share."""
    shared_group = _make_regular_group(group_id=2)
    expense = _make_mock_expense(
        expense_id=10,
        amount=200.0,
        payer_id=2,
        category_name="salidas",
        owner_share=0.0,
        all_member_ids=[1, 2],
    )
    mock_share = MagicMock()
    mock_share.expenses = [expense]
    mock_share.is_settled = False
    mock_share.balances = {"1": 0.0}

    owner_member = MagicMock()
    owner_member.id = 1
    other_member = MagicMock()
    other_member.id = 2

    svc, *_ = _build_service(
        other_groups=[shared_group],
        other_shares={2: mock_share},
        members_per_group={2: [owner_member, other_member]},
    )
    ledger = svc.get_ledger(owner_member_id=1, year=2025, month=6)

    assert ledger.mirrored_shares == []
    assert ledger.total_shares_pending == 0.0


# ---------------------------------------------------------------------------
# Test 8: Materialization called
# ---------------------------------------------------------------------------


def test_materialize_recurring_income_called():
    """_materialize_recurring_income is called with correct args during get_ledger."""
    personal_group = _make_personal_group(group_id=99)
    svc, _, _, _, income_repo = _build_service(personal_group=personal_group)

    # Expose a recurring template so we can verify the upsert call
    mock_template = MagicMock()
    mock_template.id = 5
    mock_template.label = "Sueldo"
    mock_template.amount = 2000.0
    mock_template.currency = "ARS"
    mock_template.start_year = None
    mock_template.start_month = None
    income_repo.list_recurring.return_value = [mock_template]

    svc.get_ledger(owner_member_id=1, year=2025, month=6)

    income_repo.upsert_recurring_instance.assert_called_once_with(
        personal_group_id=99,
        owner_member_id=1,
        year=2025,
        month=6,
        recurring_income_id=5,
        label="Sueldo",
        amount=2000.0,
        currency="ARS",
    )


# ---------------------------------------------------------------------------
# Test 9: get_or_create_personal_group called
# ---------------------------------------------------------------------------


def test_get_or_create_personal_group_called():
    """group_service.get_or_create_personal_group is invoked as the first step."""
    svc, group_service, *_ = _build_service()
    svc.get_ledger(owner_member_id=1, year=2025, month=6)
    group_service.get_or_create_personal_group.assert_called_once_with(1)


# ---------------------------------------------------------------------------
# Test 10: Currency propagates from recurring templates into monthly snapshots
# ---------------------------------------------------------------------------


def test_materialize_recurring_income_propagates_currency():
    """A USD recurring income template must snapshot as USD, not fall back to ARS.

    Regression: materialization dropped `currency`, so every month after the
    template's start month rendered a USD salary as ARS.
    """
    personal_group = _make_personal_group(group_id=99)
    svc, _, _, _, income_repo = _build_service(personal_group=personal_group)

    usd_template = MagicMock()
    usd_template.id = 5
    usd_template.label = "Sueldo"
    usd_template.amount = 4000.0
    usd_template.currency = "USD"
    usd_template.start_year = None
    usd_template.start_month = None
    income_repo.list_recurring.return_value = [usd_template]

    svc.get_ledger(owner_member_id=1, year=2025, month=6)

    _, kwargs = income_repo.upsert_recurring_instance.call_args
    assert kwargs["currency"] == "USD"


def test_materialize_recurring_expenses_propagates_currency():
    """A USD recurring personal expense template must snapshot as USD."""
    personal_group = _make_personal_group(group_id=99)
    svc, _, _, _, _ = _build_service(personal_group=personal_group)

    usd_template = MagicMock()
    usd_template.id = 8
    usd_template.label = "Netflix"
    usd_template.amount = 15.0
    usd_template.currency = "USD"
    usd_template.category_name = "entretenimiento"
    usd_template.start_year = None
    usd_template.start_month = None
    svc._recurring_expense_repo.list_for_group.return_value = [usd_template]

    svc.get_ledger(owner_member_id=1, year=2025, month=6)

    _, kwargs = svc._recurring_expense_repo.upsert_instance.call_args
    assert kwargs["currency"] == "USD"


# ---------------------------------------------------------------------------
# USD: everything the ledger sums is in ARS, at the rate it reports
# ---------------------------------------------------------------------------

RATE = 1500.0


def _members():
    owner = MagicMock()
    owner.id = 1
    owner.name = "Owner"
    other = MagicMock()
    other.id = 2
    other.name = "Other"
    return [owner, other]


def test_ledger_reports_the_usd_rate_it_used():
    """The front converts each USD row with this same rate, so its subtotals add up to the totals."""
    svc, *_ = _build_service()
    with patch("template.service_layer.currency_service.get_blue_rate", return_value=RATE):
        ledger = svc.get_ledger(owner_member_id=1, year=2026, month=10)
    assert ledger.usd_rate == RATE


def test_ledger_usd_rate_falls_back_to_one_without_a_rate():
    svc, *_ = _build_service()
    with patch("template.service_layer.currency_service.get_blue_rate", return_value=None):
        ledger = svc.get_ledger(owner_member_id=1, year=2026, month=10)
    assert ledger.usd_rate == 1.0


def test_mirrored_usd_share_is_converted_to_ars():
    """A US$200 group expense the owner paid, split 50/50: share and paid amount are pesos."""
    shared_group = _make_regular_group(group_id=2)
    expense = _make_mock_expense(
        expense_id=10, amount=200.0, payer_id=1, category_name="viajes", owner_share=100.0, all_member_ids=[1, 2]
    )
    expense.currency = "USD"
    share = MagicMock()
    share.expenses = [expense]
    share.is_settled = False
    share.balances = {"1": 150000.0, "2": -150000.0}

    svc, *_ = _build_service(other_groups=[shared_group], other_shares={2: share}, members_per_group={2: _members()})
    with patch("template.service_layer.currency_service.get_blue_rate", return_value=RATE):
        ledger = svc.get_ledger(owner_member_id=1, year=2026, month=10)

    item = ledger.mirrored_shares[0]
    assert item.share_amount == 150000.0
    assert item.payer_amount == 300000.0
    assert ledger.total_shares_pending == 150000.0
    assert ledger.total_paid_as_payer_unsettled == 300000.0
    assert ledger.current_balance == -300000.0


def test_group_balances_come_from_the_repository_as_is():
    """The repository derives an open month's balances (in ARS) from its rows; the ledger must
    show those, not recompute its own — two computations is how the Buzios screens diverged."""
    shared_group = _make_regular_group(group_id=2)
    expense = _make_mock_expense(
        expense_id=10, amount=200.0, payer_id=1, category_name="viajes", owner_share=100.0, all_member_ids=[1, 2]
    )
    share = MagicMock()
    share.expenses = [expense]
    share.is_settled = False
    share.balances = {"1": 150000.0, "2": -150000.0}

    svc, *_ = _build_service(other_groups=[shared_group], other_shares={2: share}, members_per_group={2: _members()})
    with patch("template.service_layer.currency_service.get_blue_rate", return_value=RATE):
        ledger = svc.get_ledger(owner_member_id=1, year=2026, month=10)

    share.recalculate_balances.assert_not_called()
    assert ledger.group_balances[0].net_balance == 150000.0


def test_mirrored_usd_exact_split_is_split_in_dollars_then_converted():
    """Regression: a USD exact split raised (US$ parts vs an ARS total) and /personal 500'd."""
    # pylint: disable=import-outside-toplevel
    from template.domain.models.models import MonthlyShare
    from template.domain.models.split import ExactAmountsSplit

    shared_group = _make_regular_group(group_id=2)
    expense = _make_mock_expense(expense_id=10, amount=200.0, payer_id=2, category_name="viajes")
    expense.currency = "USD"
    expense.split_strategy = ExactAmountsSplit({1: 150.0, 2: 50.0})
    share = MonthlyShare(2026, 10, 2)
    share.expenses = [expense]
    share.balances = {"1": -225000.0, "2": 225000.0}  # as the repository derives them

    svc, *_ = _build_service(other_groups=[shared_group], other_shares={2: share}, members_per_group={2: _members()})
    with patch("template.service_layer.currency_service.get_blue_rate", return_value=RATE):
        ledger = svc.get_ledger(owner_member_id=1, year=2026, month=10)

    assert ledger.mirrored_shares[0].share_amount == 225000.0
    assert ledger.group_balances[0].net_balance == -225000.0


def test_a_split_that_no_longer_validates_is_logged_not_raised(caplog):
    """/personal must keep loading, and the bad row must leave a trace in the logs."""
    shared_group = _make_regular_group(group_id=2)
    expense = _make_mock_expense(expense_id=77, amount=200.0, payer_id=2, category_name="viajes")
    expense.currency = "ARS"
    expense.split_strategy = MagicMock()
    expense.split_strategy.calculate_shares.side_effect = ValueError("amounts must sum to 200.0, got 150.0")
    share = MagicMock()
    share.expenses = [expense]
    share.is_settled = False
    share.balances = {"1": -10.0}
    share.group_id, share.year, share.month = 2, 2026, 10

    svc, *_ = _build_service(other_groups=[shared_group], other_shares={2: share}, members_per_group={2: _members()})
    with caplog.at_level("WARNING", logger="template.service_layer.personal_ledger_service"):
        ledger = svc.get_ledger(owner_member_id=1, year=2026, month=10)

    assert ledger.group_balances[0].net_balance == -10.0
    assert ledger.mirrored_shares == []
    messages = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert any("group 2" in m and "2026-10" in m and "77" in m and "must sum" in m for m in messages)
    assert len(messages) == 1  # the mirrored share; balances arrive already derived
