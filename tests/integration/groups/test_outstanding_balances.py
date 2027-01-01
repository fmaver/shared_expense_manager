"""The ledger's outstanding balances: every month left unsettled, not only the requested one."""

from datetime import date


def _months_from_now(n: int) -> date:
    today = date.today()
    total = today.year * 12 + (today.month - 1) + n
    return date(total // 12, total % 12 + 1, 10)


def _ghost(client, headers, group_id) -> int:
    r = client.post(f"/api/v1/groups/{group_id}/members", json={"name": "Guada"}, headers=headers)
    assert r.status_code in (200, 201), r.text
    return r.json()["data"]["memberId"]


def _spend(client, headers, group_id, payer_id, when: date, amount: float):  # pylint: disable=too-many-arguments
    r = client.post(
        f"/api/v1/groups/{group_id}/expenses/",
        json={
            "description": "super",
            "amount": amount,
            "date": when.isoformat(),
            "category": {"name": "comida"},
            "payerId": payer_id,
            "paymentType": "debit",
            "installments": 1,
            "splitStrategy": {"type": "equal"},
        },
        headers=headers,
    )
    assert r.status_code == 201, r.text


def _ledger(client, headers) -> dict:
    today = date.today()
    r = client.get(f"/api/v1/personal/ledger/{today.year}/{today.month}", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()["data"]


def test_debt_of_a_past_month_is_outstanding(client, auth_headers, primary_group_id):
    """The bug: December unsettled, January open and empty, and the home screen said zero."""
    ghost = _ghost(client, auth_headers, primary_group_id)
    past = _months_from_now(-1)
    _spend(client, auth_headers, primary_group_id, ghost, past, 1000)

    data = _ledger(client, auth_headers)

    assert data["pendingSettlementsTotal"] == 0
    assert data["outstandingTotal"] == -500
    (group,) = data["outstandingBalances"]
    assert group["sourceGroupId"] == primary_group_id
    assert group["netBalance"] == -500
    assert group["months"] == [{"year": past.year, "month": past.month, "netBalance": -500}]


def test_past_and_current_months_add_up_and_future_ones_do_not(
    client, auth_headers, primary_member_id, primary_group_id
):
    ghost = _ghost(client, auth_headers, primary_group_id)
    _spend(client, auth_headers, primary_group_id, ghost, _months_from_now(-2), 1000)
    _spend(client, auth_headers, primary_group_id, primary_member_id, _months_from_now(0), 300)
    _spend(client, auth_headers, primary_group_id, ghost, _months_from_now(1), 9000)

    data = _ledger(client, auth_headers)

    assert data["outstandingTotal"] == -350
    assert [m["netBalance"] for m in data["outstandingBalances"][0]["months"]] == [-500, 150]


def test_settled_months_are_not_outstanding(client, auth_headers, primary_group_id):
    ghost = _ghost(client, auth_headers, primary_group_id)
    past = _months_from_now(-1)
    _spend(client, auth_headers, primary_group_id, ghost, past, 1000)
    r = client.post(
        f"/api/v1/groups/{primary_group_id}/shares/settle/{past.year}/{past.month:02d}", headers=auth_headers
    )
    assert r.status_code == 200, r.text

    data = _ledger(client, auth_headers)

    assert data["outstandingTotal"] == 0
    assert data["outstandingBalances"] == []


def test_a_one_time_group_counts_every_month(client, auth_headers):
    """An occasion has no months: an expense dated next month is part of its single balance."""
    r = client.post("/api/v1/groups/", json={"name": "Viaje", "groupType": "one_time"}, headers=auth_headers)
    group_id = r.json()["data"]["id"]
    ghost = _ghost(client, auth_headers, group_id)
    _spend(client, auth_headers, group_id, ghost, _months_from_now(-3), 1000)
    _spend(client, auth_headers, group_id, ghost, _months_from_now(1), 200)

    assert _ledger(client, auth_headers)["outstandingTotal"] == -600
