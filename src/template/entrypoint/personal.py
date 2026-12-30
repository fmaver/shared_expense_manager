"""Personal API endpoints — personal group, income, and ledger."""

from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from template.adapters.database import get_db
from template.adapters.repositories import GroupRepository
from template.dependencies import (
    get_group_service,
    get_income_repository,
    get_personal_ledger_service,
    get_recurring_expense_repository,
)
from template.domain.schema_model import ResponseModel
from template.domain.schemas.group import GroupMemberResponse, GroupResponse
from template.domain.schemas.income import (
    IncomeDate,
    IncomeInstanceResponse,
    PersonalLedgerResponse,
    RecurringIncomeCreate,
    RecurringIncomeResponse,
    RecurringIncomeUpdate,
    RecurringPersonalExpenseCreate,
    RecurringPersonalExpenseResponse,
    RecurringPersonalExpenseUpdate,
    VariableIncomeCreate,
    VariableIncomeUpdate,
)
from template.service_layer.auth_service import get_current_member
from template.service_layer.group_service import GroupService
from template.service_layer.income_dates import resolve_income_period

router = APIRouter(prefix="/personal", tags=["Personal"])


# ---------------------------------------------------------------------------
# Private helpers
# ---------------------------------------------------------------------------


def _group_to_response(group, members) -> GroupResponse:
    """Convert domain Group + members list to GroupResponse schema."""
    return GroupResponse(
        id=group.id,
        name=group.name,
        status=group.status,
        group_type=group.group_type,
        created_at=group.created_at,
        members=[
            GroupMemberResponse(member_id=m.id, name=m.name, email=m.email, telephone=m.telephone, is_stub=m.is_stub)
            for m in members
        ],
    )


def _recurring_to_response(template) -> RecurringIncomeResponse:
    return RecurringIncomeResponse(
        id=template.id,
        owner_member_id=template.owner_member_id,
        personal_group_id=template.personal_group_id,
        label=template.label,
        amount=template.amount,
        currency=template.currency,
        active=template.active,
        start_year=template.start_year,
        start_month=template.start_month,
        created_at=template.created_at,
        updated_at=template.updated_at,
    )


def _instance_to_response(instance) -> IncomeInstanceResponse:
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


# ---------------------------------------------------------------------------
# Group endpoint
# ---------------------------------------------------------------------------


@router.get("/group", response_model=ResponseModel[GroupResponse])
def get_personal_group(
    current_member=Depends(get_current_member),
    group_service: GroupService = Depends(get_group_service),
    db: Session = Depends(get_db),
) -> ResponseModel[GroupResponse]:
    """Get or create the current member's personal group."""
    personal_group = group_service.get_or_create_personal_group(current_member.id)
    members = GroupRepository(db).list_members(personal_group.id)
    return ResponseModel(data=_group_to_response(personal_group, members))


# ---------------------------------------------------------------------------
# Ledger endpoint
# ---------------------------------------------------------------------------


@router.get("/ledger/{year}/{month}", response_model=ResponseModel[PersonalLedgerResponse])
def get_personal_ledger(
    year: int,
    month: int,
    current_member=Depends(get_current_member),
    ledger_service=Depends(get_personal_ledger_service),
) -> ResponseModel[PersonalLedgerResponse]:
    """Get the personal financial ledger for the given month."""
    ledger = ledger_service.get_ledger(current_member.id, year, month)
    return ResponseModel(data=ledger)


# ---------------------------------------------------------------------------
# Recurring income endpoints
# ---------------------------------------------------------------------------


@router.get("/income/recurring", response_model=ResponseModel[list[RecurringIncomeResponse]])
def list_recurring_incomes(
    current_member=Depends(get_current_member),
    group_service: GroupService = Depends(get_group_service),
    income_repo=Depends(get_income_repository),
) -> ResponseModel[list[RecurringIncomeResponse]]:
    """List all recurring income templates for the current member's personal group."""
    personal_group = group_service.get_or_create_personal_group(current_member.id)
    templates = income_repo.list_recurring(personal_group.id)
    return ResponseModel(data=[_recurring_to_response(t) for t in templates])


@router.post("/income/recurring", status_code=201, response_model=ResponseModel[RecurringIncomeResponse])
def create_recurring_income(
    data: RecurringIncomeCreate,
    current_member=Depends(get_current_member),
    group_service: GroupService = Depends(get_group_service),
    income_repo=Depends(get_income_repository),
) -> ResponseModel[RecurringIncomeResponse]:
    """Create a new recurring income template and immediately materialize it for the current month."""
    personal_group = group_service.get_or_create_personal_group(current_member.id)
    today = date.today()
    start_year = data.start_year or today.year
    start_month = data.start_month or today.month
    template = income_repo.create_recurring(
        owner_member_id=current_member.id,
        personal_group_id=personal_group.id,
        label=data.label,
        amount=data.amount,
        start_year=start_year,
        start_month=start_month,
        currency=data.currency,
    )
    # Immediately snapshot for the viewed (start) month
    income_repo.upsert_recurring_instance(
        personal_group_id=personal_group.id,
        owner_member_id=current_member.id,
        year=start_year,
        month=start_month,
        recurring_income_id=template.id,
        label=template.label,
        amount=template.amount,
        currency=template.currency,
    )
    return ResponseModel(data=_recurring_to_response(template))


@router.patch("/income/recurring/{income_id}", response_model=ResponseModel[RecurringIncomeResponse])
def update_recurring_income(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    income_id: int,
    data: RecurringIncomeUpdate,
    viewed_year: Optional[int] = None,
    viewed_month: Optional[int] = None,
    current_member=Depends(get_current_member),
    group_service: GroupService = Depends(get_group_service),
    income_repo=Depends(get_income_repository),
) -> ResponseModel[RecurringIncomeResponse]:
    """Update a recurring income template.

    Re-syncs the current calendar month's snapshot. If the caller passes
    viewed_year/viewed_month (the month the user is currently looking at),
    that month's snapshot is also updated so the change is immediately visible.
    """
    personal_group = group_service.get_or_create_personal_group(current_member.id)
    template = income_repo.get_recurring(income_id)
    if not template or template.personal_group_id != personal_group.id:
        raise HTTPException(status_code=404, detail="Recurring income not found")
    updated = income_repo.update_recurring(
        income_id, label=data.label, amount=data.amount, active=data.active, currency=data.currency
    )
    today = date.today()
    # Use the viewed month as the start point; fall back to today if not provided
    start_year = viewed_year or today.year
    start_month = viewed_month or today.month
    # Bulk-update ALL existing snapshots from the viewed month onwards so already-materialized
    # future months also reflect the change (not-yet-materialized months pick it up from the template)
    income_repo.update_recurring_instances_from_month_onwards(
        personal_group_id=personal_group.id,
        recurring_income_id=income_id,
        year=start_year,
        month=start_month,
        new_label=updated.label,
        new_amount=updated.amount,
        new_currency=updated.currency,
    )
    return ResponseModel(data=_recurring_to_response(updated))


@router.delete("/income/recurring/{income_id}", response_model=ResponseModel[RecurringIncomeResponse])
def delete_recurring_income(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    income_id: int,
    viewed_year: Optional[int] = None,
    viewed_month: Optional[int] = None,
    current_member=Depends(get_current_member),
    group_service: GroupService = Depends(get_group_service),
    income_repo=Depends(get_income_repository),
) -> ResponseModel[RecurringIncomeResponse]:
    """Deactivate a recurring income template from the viewed month onwards.

    Instances before the viewed month are preserved as historical record.
    All instances from the viewed month forward are deleted.
    """
    personal_group = group_service.get_or_create_personal_group(current_member.id)
    template = income_repo.get_recurring(income_id)
    if not template or template.personal_group_id != personal_group.id:
        raise HTTPException(status_code=404, detail="Recurring income not found")
    today = date.today()
    del_year = viewed_year or today.year
    del_month = viewed_month or today.month
    if income_repo.has_instances(income_id):
        # Deactivate to stop future materialization; delete from viewed month onwards
        updated = income_repo.update_recurring(income_id, active=False)
        income_repo.delete_recurring_instances_from_month_onwards(
            personal_group_id=personal_group.id,
            recurring_income_id=income_id,
            year=del_year,
            month=del_month,
        )
        return ResponseModel(data=_recurring_to_response(updated))
    income_repo.delete_recurring(income_id)
    return ResponseModel(data=_recurring_to_response(template))


# ---------------------------------------------------------------------------
# Variable income endpoints
# ---------------------------------------------------------------------------


@router.get("/income/variable/{year}/{month}", response_model=ResponseModel[list[IncomeInstanceResponse]])
def list_variable_incomes(
    year: int,
    month: int,
    current_member=Depends(get_current_member),
    group_service: GroupService = Depends(get_group_service),
    income_repo=Depends(get_income_repository),
) -> ResponseModel[list[IncomeInstanceResponse]]:
    """List variable (one-off) income entries for the given month."""
    personal_group = group_service.get_or_create_personal_group(current_member.id)
    instances = income_repo.list_instances_for_month(personal_group.id, year, month)
    variable = [i for i in instances if i.source == "variable"]
    return ResponseModel(data=[_instance_to_response(i) for i in variable])


@router.get("/income/similar", response_model=ResponseModel[list[IncomeInstanceResponse]])
def find_similar_incomes(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    income_date: IncomeDate = Query(..., alias="date"),
    amount: float = Query(..., gt=0),
    label: str = Query(..., min_length=1),
    currency: str = Query("ARS"),
    current_member=Depends(get_current_member),
    group_service: GroupService = Depends(get_group_service),
    ledger_service=Depends(get_personal_ledger_service),
) -> ResponseModel[list[IncomeInstanceResponse]]:
    """Income entries that may be duplicates of the one-off about to be created."""
    personal_group = group_service.get_or_create_personal_group(current_member.id)
    similar = ledger_service.find_similar_incomes(
        personal_group.id, current_member.id, income_date, amount, label, currency
    )
    return ResponseModel(data=[_instance_to_response(i) for i in similar])


@router.post("/income/variable", status_code=201, response_model=ResponseModel[IncomeInstanceResponse])
def create_variable_income(
    data: VariableIncomeCreate,
    current_member=Depends(get_current_member),
    group_service: GroupService = Depends(get_group_service),
    income_repo=Depends(get_income_repository),
) -> ResponseModel[IncomeInstanceResponse]:
    """Create a one-off variable income entry."""
    year, month, income_date = resolve_income_period(data.year, data.month, data.income_date)
    personal_group = group_service.get_or_create_personal_group(current_member.id)
    instance = income_repo.create_variable_instance(
        personal_group_id=personal_group.id,
        owner_member_id=current_member.id,
        year=year,
        month=month,
        income_date=income_date,
        label=data.label,
        amount=data.amount,
        currency=data.currency,
    )
    return ResponseModel(data=_instance_to_response(instance))


@router.patch("/income/variable/{instance_id}", response_model=ResponseModel[IncomeInstanceResponse])
def update_variable_income(
    instance_id: int,
    data: VariableIncomeUpdate,
    current_member=Depends(get_current_member),
    group_service: GroupService = Depends(get_group_service),
    income_repo=Depends(get_income_repository),
) -> ResponseModel[IncomeInstanceResponse]:
    """Update a variable income entry."""
    personal_group = group_service.get_or_create_personal_group(current_member.id)
    instance = income_repo.get_instance(instance_id)
    if not instance or instance.personal_group_id != personal_group.id:
        raise HTTPException(status_code=404, detail="Income entry not found")
    if data.income_date is not None and instance.source != "variable":
        raise HTTPException(status_code=400, detail="A recurring income has no date")
    updated = income_repo.update_instance(
        instance_id, label=data.label, amount=data.amount, currency=data.currency, income_date=data.income_date
    )
    return ResponseModel(data=_instance_to_response(updated))


@router.delete("/income/variable/{instance_id}", status_code=204)
def delete_variable_income(
    instance_id: int,
    current_member=Depends(get_current_member),
    group_service: GroupService = Depends(get_group_service),
    income_repo=Depends(get_income_repository),
):
    """Delete a variable income entry."""
    personal_group = group_service.get_or_create_personal_group(current_member.id)
    instance = income_repo.get_instance(instance_id)
    if not instance or instance.personal_group_id != personal_group.id:
        raise HTTPException(status_code=404, detail="Income entry not found")
    income_repo.delete_instance(instance_id)


# ---------------------------------------------------------------------------
# Recurring personal expense endpoints
# ---------------------------------------------------------------------------


def _recurring_expense_to_response(template) -> RecurringPersonalExpenseResponse:
    return RecurringPersonalExpenseResponse(
        id=template.id,
        personal_group_id=template.personal_group_id,
        owner_member_id=template.owner_member_id,
        label=template.label,
        amount=template.amount,
        currency=template.currency,
        category_name=template.category_name,
        active=template.active,
        start_year=template.start_year,
        start_month=template.start_month,
        created_at=template.created_at,
        updated_at=template.updated_at,
    )


@router.get("/expenses/recurring", response_model=ResponseModel[list[RecurringPersonalExpenseResponse]])
def list_recurring_expenses(
    current_member=Depends(get_current_member),
    group_service: GroupService = Depends(get_group_service),
    recurring_expense_repo=Depends(get_recurring_expense_repository),
) -> ResponseModel[list[RecurringPersonalExpenseResponse]]:
    """List all recurring personal expense templates (including inactive) for the current member."""
    personal_group = group_service.get_or_create_personal_group(current_member.id)
    templates = recurring_expense_repo.list_for_group(personal_group.id)
    return ResponseModel(data=[_recurring_expense_to_response(t) for t in templates])


@router.post("/expenses/recurring", status_code=201, response_model=ResponseModel[RecurringPersonalExpenseResponse])
def create_recurring_expense(
    data: RecurringPersonalExpenseCreate,
    current_member=Depends(get_current_member),
    group_service: GroupService = Depends(get_group_service),
    recurring_expense_repo=Depends(get_recurring_expense_repository),
) -> ResponseModel[RecurringPersonalExpenseResponse]:
    """Create a new recurring personal expense template and immediately materialize it for the start month."""
    personal_group = group_service.get_or_create_personal_group(current_member.id)
    today = date.today()
    start_year = data.start_year or today.year
    start_month = data.start_month or today.month
    template = recurring_expense_repo.create(
        personal_group_id=personal_group.id,
        owner_member_id=current_member.id,
        label=data.label,
        amount=data.amount,
        category_name=data.category_name,
        start_year=start_year,
        start_month=start_month,
        currency=data.currency,
    )
    # Immediately snapshot for the start month
    recurring_expense_repo.upsert_instance(
        personal_group_id=personal_group.id,
        recurring_expense_id=template.id,
        year=start_year,
        month=start_month,
        label=template.label,
        amount=template.amount,
        category_name=template.category_name,
        currency=template.currency,
    )
    return ResponseModel(data=_recurring_expense_to_response(template))


@router.patch("/expenses/recurring/{expense_id}", response_model=ResponseModel[RecurringPersonalExpenseResponse])
def update_recurring_expense(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    expense_id: int,
    data: RecurringPersonalExpenseUpdate,
    viewed_year: Optional[int] = None,
    viewed_month: Optional[int] = None,
    current_member=Depends(get_current_member),
    group_service: GroupService = Depends(get_group_service),
    recurring_expense_repo=Depends(get_recurring_expense_repository),
) -> ResponseModel[RecurringPersonalExpenseResponse]:
    """Update a recurring personal expense template.

    Re-syncs the current calendar month's instances. If the caller passes
    viewed_year/viewed_month (the month the user is currently looking at),
    instances from that month onwards are also updated.
    """
    personal_group = group_service.get_or_create_personal_group(current_member.id)
    template = recurring_expense_repo.get(expense_id)
    if not template or template.personal_group_id != personal_group.id:
        raise HTTPException(status_code=404, detail="Recurring expense not found")
    updated = recurring_expense_repo.update(
        expense_id,
        label=data.label,
        amount=data.amount,
        category_name=data.category_name,
        active=data.active,
        currency=data.currency,
    )
    today = date.today()
    months_to_sync = {(today.year, today.month)}
    if viewed_year and viewed_month:
        months_to_sync.add((viewed_year, viewed_month))
    for yr, mo in months_to_sync:
        recurring_expense_repo.update_instances_from_month_onwards(
            personal_group_id=personal_group.id,
            recurring_expense_id=expense_id,
            year=yr,
            month=mo,
            new_label=updated.label,
            new_amount=updated.amount,
            new_category_name=updated.category_name,
            new_currency=updated.currency,
        )
    return ResponseModel(data=_recurring_expense_to_response(updated))


@router.delete("/expenses/recurring/{expense_id}", response_model=ResponseModel[RecurringPersonalExpenseResponse])
def delete_recurring_expense(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    expense_id: int,
    viewed_year: Optional[int] = None,
    viewed_month: Optional[int] = None,
    current_member=Depends(get_current_member),
    group_service: GroupService = Depends(get_group_service),
    recurring_expense_repo=Depends(get_recurring_expense_repository),
) -> ResponseModel[RecurringPersonalExpenseResponse]:
    """Deactivate a recurring personal expense template from the viewed month onwards.

    Instances before the viewed month are preserved as historical record.
    All instances from the viewed month forward are deleted.
    If the template has no instances at all, it is hard-deleted.
    """
    personal_group = group_service.get_or_create_personal_group(current_member.id)
    template = recurring_expense_repo.get(expense_id)
    if not template or template.personal_group_id != personal_group.id:
        raise HTTPException(status_code=404, detail="Recurring expense not found")
    today = date.today()
    del_year = viewed_year or today.year
    del_month = viewed_month or today.month
    if recurring_expense_repo.has_instances(expense_id):
        # Deactivate to stop future materialization; delete from viewed month onwards
        updated = recurring_expense_repo.update(expense_id, active=False)
        recurring_expense_repo.delete_instances_from_month_onwards(
            personal_group_id=personal_group.id,
            recurring_expense_id=expense_id,
            year=del_year,
            month=del_month,
        )
        return ResponseModel(data=_recurring_expense_to_response(updated))
    recurring_expense_repo.hard_delete(expense_id)
    return ResponseModel(data=_recurring_expense_to_response(template))
