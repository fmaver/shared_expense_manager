"""How search rows are grouped into "purchases" (the unit the 50-result cap counts)."""

from template.domain.schemas.search import ExpenseSearchResult
from template.service_layer.search_service import SearchService


def _row(**over) -> ExpenseSearchResult:
    fields = {
        "kind": "expense",
        "id": 1,
        "parent_expense_id": None,
        "description": "x",
        "amount": 100.0,
        "currency": "ARS",
        "your_share": None,
        "date": None,
        "category": "",
        "group_id": 10,
        "group_name": "Personal",
        "group_type": "personal",
        "payer_id": 1,
        "payer_name": "Tester",
        "installment_no": 1,
        "installments": 1,
        "period_year": 2026,
        "period_month": 1,
        "period_settled": None,
        "recurring_template_id": None,
    }
    fields.update(over)
    return ExpenseSearchResult(**fields)


def test_fixed_and_recurring_income_with_same_template_id_are_separate_purchases():
    # Two tables, two sequences: both template ids can be 1 in the same personal group.
    fixed = _row(kind="recurring_personal", id=1, recurring_template_id=1)
    income = _row(kind="income", id=1, recurring_template_id=1)
    assert len(SearchService._group_into_purchases([], [fixed], [income])) == 2


def test_each_variable_income_is_its_own_purchase():
    first, second = _row(kind="income", id=1), _row(kind="income", id=2)
    assert len(SearchService._group_into_purchases([], [], [first, second])) == 2


def test_months_of_one_recurring_income_are_one_purchase():
    rows = [_row(kind="income", id=i, recurring_template_id=7, period_month=i) for i in (1, 2, 3)]
    assert len(SearchService._group_into_purchases([], [], rows)) == 1
