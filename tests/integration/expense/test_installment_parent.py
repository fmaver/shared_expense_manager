"""Las listas del mes dicen a qué compra pertenece cada cuota.

`_to_domain_monthly_share` no copiaba `parent_expense_id`: la base lo tenía, pero el grupo y el
resumen personal devolvían `null` en las cuotas 2..N, y la app no podía ir a la cuota 1.
"""

import datetime

import pytest
from dateutil.relativedelta import relativedelta

PURCHASE = datetime.date(2026, 11, 5)


def _buy_in_three(client, auth_headers, group_id, payer_id) -> int:
    r = client.post(
        f"/api/v1/groups/{group_id}/expenses/",
        json={
            "description": "Heladera",
            "amount": 90000.0,
            "date": PURCHASE.isoformat(),
            "category": {"name": "otros"},
            "payerId": payer_id,
            "paymentType": "credit",
            "installments": 3,
            "splitStrategy": {"type": "equal"},
        },
        headers=auth_headers,
    )
    assert r.status_code == 201, r.text
    return r.json()["data"]["id"]


def _get(client, auth_headers, path):
    r = client.get(f"/api/v1{path}", headers=auth_headers)
    assert r.status_code == 200, r.text
    return r.json()["data"]


@pytest.mark.parametrize("installment_no", [1, 2, 3])
def test_group_month_links_each_installment_to_the_first(
    client, auth_headers, primary_member_id, primary_group_id, installment_no
):
    parent_id = _buy_in_three(client, auth_headers, primary_group_id, primary_member_id)
    month = PURCHASE + relativedelta(months=installment_no)

    [row] = _get(client, auth_headers, f"/groups/{primary_group_id}/shares/{month.year}/{month.month}")["expenses"]

    assert row["installmentNo"] == installment_no
    assert row["parentExpenseId"] == (None if installment_no == 1 else parent_id)


def test_personal_ledger_links_an_installment_to_the_first(client, auth_headers, primary_member_id):
    personal_id = _get(client, auth_headers, "/personal/group")["id"]
    parent_id = _buy_in_three(client, auth_headers, personal_id, primary_member_id)

    [row] = _get(client, auth_headers, "/personal/ledger/2027/1")["personalExpenses"]

    assert row["installmentNo"] == 2
    assert row["parentExpenseId"] == parent_id
