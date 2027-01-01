"""GET /groups/{id}/expenses/similar?allGroups=true — duplicates typed in another group."""

import pytest

DATE = "2026-05-15"


@pytest.fixture(name="personal_id")
def _personal_id(client, auth_headers) -> int:
    r = client.get("/api/v1/personal/group", headers=auth_headers)
    assert r.status_code == 200, r.text
    return r.json()["data"]["id"]


def _ghost(client, headers, group_id, name="Guada") -> int:
    r = client.post(f"/api/v1/groups/{group_id}/members", json={"name": name}, headers=headers)
    assert r.status_code in (200, 201), r.text
    return r.json()["data"]["memberId"]


def _create(client, headers, group_id, payer_id, **overrides):
    payload = {
        "description": "Coto",
        "amount": 1500.0,
        "date": DATE,
        "category": {"name": "comida"},
        "payerId": payer_id,
        "paymentType": "debit",
        "installments": 1,
        "splitStrategy": {"type": "equal"},
        **overrides,
    }
    r = client.post(f"/api/v1/groups/{group_id}/expenses/", json=payload, headers=headers)
    assert r.status_code == 201, r.text


def _similar(client, headers, group_id, **overrides):
    params = {
        "year": 2026,
        "month": 5,
        "amount": 1500.0,
        "description": "coto",
        "date": DATE,
        "allGroups": "true",
        **overrides,
    }
    r = client.get(f"/api/v1/groups/{group_id}/expenses/similar", params=params, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()["data"]


def test_group_expense_is_found_when_adding_to_personal(
    client, auth_headers, primary_member_id, primary_group_id, personal_id
):
    _create(client, auth_headers, primary_group_id, primary_member_id)

    (match,) = _similar(client, auth_headers, personal_id)

    assert match["groupId"] == primary_group_id
    assert match["groupName"] == "Test Group"
    assert match["isPersonal"] is False


def test_personal_expense_is_found_when_adding_to_a_group(
    client, auth_headers, primary_member_id, primary_group_id, personal_id
):
    _create(client, auth_headers, personal_id, primary_member_id)

    (match,) = _similar(client, auth_headers, primary_group_id)

    assert match["groupId"] == personal_id
    assert match["isPersonal"] is True


def test_without_all_groups_only_this_group_is_checked(
    client, auth_headers, primary_member_id, primary_group_id, personal_id
):
    """The app version already installed doesn't say where a match is, so it keeps the old scope."""
    _create(client, auth_headers, primary_group_id, primary_member_id)

    assert _similar(client, auth_headers, personal_id, allGroups="false") == []


def test_this_groups_match_comes_first_even_if_less_close(
    client, auth_headers, primary_member_id, primary_group_id, personal_id
):
    _create(client, auth_headers, primary_group_id, primary_member_id)
    _create(client, auth_headers, personal_id, primary_member_id, amount=1480.0)

    found = _similar(client, auth_headers, personal_id)

    assert [m["groupId"] for m in found] == [personal_id, primary_group_id]


def test_other_peoples_expenses_in_another_group_do_not_count(client, auth_headers, primary_group_id, personal_id):
    guada, beto = _ghost(client, auth_headers, primary_group_id), _ghost(client, auth_headers, primary_group_id, "Beto")
    between_them = {"type": "equal", "participantIds": [guada, beto]}
    _create(client, auth_headers, primary_group_id, guada, splitStrategy=between_them)

    assert _similar(client, auth_headers, personal_id) == []
    # in the group it is going to, any match counts, as always
    assert len(_similar(client, auth_headers, primary_group_id)) == 1


def test_an_expense_someone_else_paid_for_me_counts(client, auth_headers, primary_group_id, personal_id):
    guada = _ghost(client, auth_headers, primary_group_id)
    _create(client, auth_headers, primary_group_id, guada)

    assert len(_similar(client, auth_headers, personal_id)) == 1


def test_loans_in_another_group_do_not_count(client, auth_headers, primary_member_id, primary_group_id, personal_id):
    _ghost(client, auth_headers, primary_group_id)
    _create(client, auth_headers, primary_group_id, primary_member_id, category={"name": "prestamo"})

    assert _similar(client, auth_headers, personal_id) == []


def test_groups_the_caller_is_not_in_are_never_searched(client, auth_headers, primary_member_id, primary_group_id):
    _create(client, auth_headers, primary_group_id, primary_member_id)
    client.post(
        "/api/v1/auth/register",
        json={"name": "Otro", "telephone": "5499911112222", "email": "otro@example.com", "password": "secret123"},
    )
    r = client.post("/api/v1/auth/token", data={"username": "otro@example.com", "password": "secret123"})
    outsider = {"Authorization": f"Bearer {r.json()['access_token']}"}

    assert _similar(client, outsider, primary_group_id) == []


def test_credit_purchase_matches_by_its_total(client, auth_headers, primary_member_id, primary_group_id, personal_id):
    _create(client, auth_headers, primary_group_id, primary_member_id, paymentType="credit", installments=3)

    (match,) = _similar(client, auth_headers, personal_id)

    assert match["installments"] == 3
    assert match["amount"] == pytest.approx(500.0)


def test_a_recurring_match_says_so(client, auth_headers, primary_member_id, primary_group_id, personal_id):
    """The app needs it to open the right month: recurring credit rows aren't filed a month ahead."""
    r = client.post(
        f"/api/v1/groups/{primary_group_id}/expenses/recurring/",
        json={
            "description": "Coto",
            "amount": 1500.0,
            "category": "comida",
            "payerId": primary_member_id,
            "paymentType": "credit",
            "splitStrategy": {"type": "equal"},
            "startYear": 2026,
            "startMonth": 5,
        },
        headers=auth_headers,
    )
    assert r.status_code == 201, r.text
    r = client.get(f"/api/v1/groups/{primary_group_id}/shares/2026/05", headers=auth_headers)
    assert r.status_code == 200, r.text

    (match,) = _similar(client, auth_headers, personal_id)

    assert match["recurringTemplateId"] is not None
