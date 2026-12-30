"""Integration tests for GET /search/expenses."""

from datetime import date

from sqlalchemy import text

from template.adapters.database import SessionLocal


def _expense(payer_id, description, amount=1000.0, when="2026-05-10", category="comida", **extra):
    payload = {
        "description": description,
        "amount": amount,
        "date": when,
        "category": {"name": category},
        "payerId": payer_id,
        "paymentType": "debit",
        "installments": 1,
        "splitStrategy": {"type": "equal"},
    }
    payload.update(extra)
    return payload


def _post(client, headers, group_id, payload):
    r = client.post(f"/api/v1/groups/{group_id}/expenses/", json=payload, headers=headers)
    assert r.status_code == 201, r.text
    return r.json()["data"]


def _search(client, headers, q, group_id=None):
    params = {"q": q}
    if group_id is not None:
        params["groupId"] = group_id
    r = client.get("/api/v1/search/expenses", params=params, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()["data"]


def _other_user(client):
    client.post(
        "/api/v1/auth/register",
        json={"name": "Extraño", "telephone": "5499933334444", "email": "x@example.com", "password": "secret123"},
    )
    token = client.post("/api/v1/auth/token", data={"username": "x@example.com", "password": "secret123"}).json()[
        "access_token"
    ]
    return {"Authorization": f"Bearer {token}"}


def test_matches_every_word_in_description(client, auth_headers, primary_member_id, primary_group_id):
    _post(client, auth_headers, primary_group_id, _expense(primary_member_id, "Cena en el centro"))
    _post(client, auth_headers, primary_group_id, _expense(primary_member_id, "Cena en casa"))
    data = _search(client, auth_headers, "cena centro")
    assert [r["description"] for r in data["results"]] == ["Cena en el centro"]
    assert data["hasMore"] is False


def test_matches_without_accents(client, auth_headers, primary_member_id, primary_group_id):
    _post(client, auth_headers, primary_group_id, _expense(primary_member_id, "Café con medialunas"))
    assert len(_search(client, auth_headers, "cafe")["results"]) == 1


def test_matches_payer_name(client, auth_headers, primary_member_id, primary_group_id):
    _post(client, auth_headers, primary_group_id, _expense(primary_member_id, "Luz"))
    results = _search(client, auth_headers, "tester")["results"]  # the auth_headers member is "Tester"
    assert [r["description"] for r in results] == ["Luz"]
    assert results[0]["payerName"] == "Tester"


def test_matches_exact_amount_with_local_format(client, auth_headers, primary_member_id, primary_group_id):
    _post(client, auth_headers, primary_group_id, _expense(primary_member_id, "Carnicería", amount=24000.0))
    _post(client, auth_headers, primary_group_id, _expense(primary_member_id, "Verdulería", amount=2400.0))
    assert [r["description"] for r in _search(client, auth_headers, "24.000")["results"]] == ["Carnicería"]


def test_wildcards_are_literal(client, auth_headers, primary_member_id, primary_group_id):
    _post(client, auth_headers, primary_group_id, _expense(primary_member_id, "Supermercado"))
    assert _search(client, auth_headers, "%%")["results"] == []
    assert _search(client, auth_headers, "__")["results"] == []


def test_finds_loans_by_description_amount_and_kind(client, auth_headers, primary_member_id, primary_group_id):
    _post(client, auth_headers, primary_group_id, _expense(primary_member_id, "Luz", amount=500.0))
    _post(
        client,
        auth_headers,
        primary_group_id,
        _expense(primary_member_id, "Para el alquiler", amount=7000.0, category="prestamo"),
    )
    for q in ("alquiler", "7.000", "préstamo", "Préstamos", "transf", "prestamo tester"):
        results = _search(client, auth_headers, q, group_id=primary_group_id)["results"]
        assert [(r["description"], r["category"]) for r in results] == [("Para el alquiler", "prestamo")], q


def test_part_of_a_kind_word_does_not_bring_every_loan(client, auth_headers, primary_member_id, primary_group_id):
    _post(client, auth_headers, primary_group_id, _expense(primary_member_id, "Alquiler", category="prestamo"))
    _post(client, auth_headers, primary_group_id, _expense(primary_member_id, "Regalo Fer"))
    assert [r["description"] for r in _search(client, auth_headers, "fer")["results"]] == ["Regalo Fer"]


def test_finds_the_payments_that_settle_a_month(client, auth_headers, primary_member_id, primary_group_id):
    client.post(f"/api/v1/groups/{primary_group_id}/members", json={"name": "Ana"}, headers=auth_headers)
    _post(client, auth_headers, primary_group_id, _expense(primary_member_id, "Luz", amount=3000.0))
    client.post(f"/api/v1/groups/{primary_group_id}/shares/settle/2026/05", headers=auth_headers)

    results = _search(client, auth_headers, "balance")["results"]

    assert [(r["category"], r["amount"], r["payerName"]) for r in results] == [("balance", 1500.0, "Ana")]


def test_finds_movements_by_who_received_the_money(client, auth_headers, primary_member_id, primary_group_id):
    client.post(f"/api/v1/groups/{primary_group_id}/members", json={"name": "Ána"}, headers=auth_headers)
    members = client.get(f"/api/v1/groups/{primary_group_id}/members", headers=auth_headers).json()["data"]
    ana = next(m["memberId"] for m in members if m["name"] == "Ána")
    split = {"type": "exact", "amounts": {str(primary_member_id): 0, str(ana): 7000.0}}
    loan = _expense(primary_member_id, "Alquiler", amount=7000.0, category="prestamo", splitStrategy=split)
    _post(client, auth_headers, primary_group_id, loan)
    # Everyone takes part in an ordinary expense: that is not receiving money.
    _post(client, auth_headers, primary_group_id, _expense(primary_member_id, "Luz", amount=3000.0))

    for q in ("ana", "préstamo ana", "alquiler ana"):
        results = _search(client, auth_headers, q)["results"]
        assert [(r["description"], r["payerName"], r["receiverName"]) for r in results] == [
            ("Alquiler", "Tester", "Ána")
        ], q
    # The other way round: a zero part received nothing.
    assert _search(client, auth_headers, "luz")["results"][0]["receiverName"] is None

    # A settle payment goes the other way: Ána pays, "tester" receives (its split is a percentage).
    client.post(f"/api/v1/groups/{primary_group_id}/shares/settle/2026/05", headers=auth_headers)
    paid = [r for r in _search(client, auth_headers, "balance tester")["results"] if r["category"] == "balance"]
    assert [(r["payerName"], r["receiverName"]) for r in paid] == [("Ána", "Tester")]


def test_an_ordinary_category_is_not_searched(client, auth_headers, primary_member_id, primary_group_id):
    _post(client, auth_headers, primary_group_id, _expense(primary_member_id, "Luz", category="servicios"))
    assert _search(client, auth_headers, "servicios")["results"] == []


def test_one_row_per_installment_with_period_and_state(client, auth_headers, primary_member_id, primary_group_id):
    _post(
        client,
        auth_headers,
        primary_group_id,
        _expense(primary_member_id, "Equipo ski", amount=3000.0, paymentType="credit", installments=3),
    )
    results = _search(client, auth_headers, "ski")["results"]
    assert len(results) == 3
    assert sorted(r["installmentNo"] for r in results) == [1, 2, 3]
    assert all(r["installments"] == 3 for r in results)
    assert all(r["periodSettled"] is False for r in results)
    assert len({(r["periodYear"], r["periodMonth"]) for r in results}) == 3


def test_never_returns_expenses_from_a_group_you_are_not_in(client, auth_headers, primary_member_id, primary_group_id):
    _post(client, auth_headers, primary_group_id, _expense(primary_member_id, "Secreto"))
    stranger = _other_user(client)
    assert _search(client, stranger, "secreto")["results"] == []
    r = client.get("/api/v1/search/expenses", params={"q": "secreto", "groupId": primary_group_id}, headers=stranger)
    assert r.status_code == 403


def test_group_scope_limits_to_that_group(client, auth_headers, primary_member_id, primary_group_id):
    other = client.post("/api/v1/groups/", json={"name": "Viaje"}, headers=auth_headers).json()["data"]["id"]
    _post(client, auth_headers, primary_group_id, _expense(primary_member_id, "Nafta casa"))
    _post(client, auth_headers, other, _expense(primary_member_id, "Nafta viaje"))
    results = _search(client, auth_headers, "nafta", group_id=other)["results"]
    assert [r["description"] for r in results] == ["Nafta viaje"]
    assert results[0]["groupName"] == "Viaje"


def test_archived_group_still_searchable(client, auth_headers, primary_member_id, primary_group_id):
    _post(client, auth_headers, primary_group_id, _expense(primary_member_id, "Heladera", amount=10.0))
    # settle so the member carries no balance and is allowed to archive
    client.post(f"/api/v1/groups/{primary_group_id}/shares/settle/2026/05", headers=auth_headers)
    r = client.post(f"/api/v1/groups/{primary_group_id}/archive", headers=auth_headers)
    assert r.status_code in (200, 204), r.text
    assert len(_search(client, auth_headers, "heladera")["results"]) == 1


def test_includes_personal_fixed_expenses_without_date(client, auth_headers):
    today = date.today()
    client.get("/api/v1/personal/group", headers=auth_headers)
    r = client.post(
        "/api/v1/personal/expenses/recurring",
        json={
            "label": "Prepaga",
            "amount": 50000.0,
            "categoryName": "salud",
            "startYear": today.year,
            "startMonth": today.month,
        },
        headers=auth_headers,
    )
    assert r.status_code == 201, r.text
    client.get(f"/api/v1/personal/ledger/{today.year}/{today.month}", headers=auth_headers)  # materializes

    results = _search(client, auth_headers, "prepaga")["results"]
    assert len(results) == 1
    assert results[0]["kind"] == "recurring_personal"
    assert results[0]["date"] is None
    assert (results[0]["periodYear"], results[0]["periodMonth"]) == (today.year, today.month)
    assert results[0]["periodSettled"] is None


def test_caps_at_fifty_with_has_more(client, auth_headers, primary_member_id, primary_group_id):
    for i in range(51):
        _post(client, auth_headers, primary_group_id, _expense(primary_member_id, f"Kiosco {i}", amount=1.0 + i))
    data = _search(client, auth_headers, "kiosco")
    assert len(data["results"]) == 50
    assert data["hasMore"] is True


def test_too_short_query_returns_empty(client, auth_headers, primary_member_id, primary_group_id):
    _post(client, auth_headers, primary_group_id, _expense(primary_member_id, "Agua"))
    assert _search(client, auth_headers, "a")["results"] == []


def test_credit_installments_share_the_same_parent_expense_id(
    client, auth_headers, primary_member_id, primary_group_id
):
    _post(
        client,
        auth_headers,
        primary_group_id,
        _expense(primary_member_id, "Heladera nueva", amount=3000.0, paymentType="credit", installments=3),
    )
    results = _search(client, auth_headers, "heladera")["results"]
    assert len(results) == 3
    first_installment_id = min(r["id"] for r in results if r["installmentNo"] == 1)
    assert all(r["parentExpenseId"] == first_installment_id for r in results)


def test_simple_expense_parent_expense_id_is_its_own_id(client, auth_headers, primary_member_id, primary_group_id):
    _post(client, auth_headers, primary_group_id, _expense(primary_member_id, "Pan"))
    results = _search(client, auth_headers, "pan")["results"]
    assert len(results) == 1
    assert results[0]["parentExpenseId"] == results[0]["id"]


def test_your_share_equal_split_two_members(client, auth_headers, primary_member_id, primary_group_id):
    client.post(f"/api/v1/groups/{primary_group_id}/members", json={"name": "Ghost"}, headers=auth_headers)
    _post(client, auth_headers, primary_group_id, _expense(primary_member_id, "Cena compartida", amount=1000.0))
    results = _search(client, auth_headers, "compartida")["results"]
    assert len(results) == 1
    assert results[0]["yourShare"] == 500.0


def test_your_share_zero_when_not_a_participant(client, auth_headers, primary_member_id, primary_group_id):
    ghost = client.post(
        f"/api/v1/groups/{primary_group_id}/members", json={"name": "Ghost"}, headers=auth_headers
    ).json()["data"]["memberId"]
    _post(
        client,
        auth_headers,
        primary_group_id,
        _expense(
            primary_member_id,
            "Gasto solo del ghost",
            amount=1000.0,
            splitStrategy={"type": "exact", "amounts": {str(ghost): 1000.0}},
        ),
    )
    results = _search(client, auth_headers, "ghost")["results"]
    assert len(results) == 1
    assert results[0]["yourShare"] == 0.0


def test_your_share_is_null_for_personal_group_and_recurring_personal(client, auth_headers, primary_member_id):
    today = date.today()
    personal_group_id = client.get("/api/v1/personal/group", headers=auth_headers).json()["data"]["id"]
    _post(client, auth_headers, personal_group_id, _expense(primary_member_id, "Supermercado personal"))

    r = client.post(
        "/api/v1/personal/expenses/recurring",
        json={
            "label": "Gimnasio",
            "amount": 20000.0,
            "categoryName": "salud",
            "startYear": today.year,
            "startMonth": today.month,
        },
        headers=auth_headers,
    )
    assert r.status_code == 201, r.text
    client.get(f"/api/v1/personal/ledger/{today.year}/{today.month}", headers=auth_headers)  # materializes

    results = _search(client, auth_headers, "personal")["results"]
    assert len(results) == 1
    assert results[0]["yourShare"] is None
    assert results[0]["parentExpenseId"] == results[0]["id"]

    fixed_results = _search(client, auth_headers, "gimnasio")["results"]
    assert len(fixed_results) == 1
    assert fixed_results[0]["kind"] == "recurring_personal"
    assert fixed_results[0]["yourShare"] is None
    assert fixed_results[0]["parentExpenseId"] is None


def test_caps_at_fifty_purchases_not_rows(client, auth_headers, primary_member_id, primary_group_id):
    for i in range(49):
        _post(
            client, auth_headers, primary_group_id, _expense(primary_member_id, f"Kiosco purchase {i}", amount=1.0 + i)
        )
    _post(
        client,
        auth_headers,
        primary_group_id,
        _expense(primary_member_id, "Kiosco purchase credito", amount=600.0, paymentType="credit", installments=6),
    )
    data = _search(client, auth_headers, "kiosco purchase")
    assert len(data["results"]) == 55
    assert data["hasMore"] is False


def test_caps_at_fifty_purchases_with_has_more(client, auth_headers, primary_member_id, primary_group_id):
    for i in range(51):
        _post(client, auth_headers, primary_group_id, _expense(primary_member_id, f"Kiosco cap {i}", amount=1.0 + i))
    data = _search(client, auth_headers, "kiosco cap")
    assert len(data["results"]) == 50
    assert data["hasMore"] is True
    purchase_keys = {r["parentExpenseId"] for r in data["results"]}
    assert len(purchase_keys) == 50


def _mark_group_deleted(group_id: int) -> None:
    with SessionLocal() as session:
        session.execute(text("UPDATE groups SET status = 'deleted' WHERE id = :id"), {"id": group_id})
        session.commit()


def test_deleted_group_is_forbidden_even_for_a_member(client, auth_headers, primary_member_id, primary_group_id):
    _post(client, auth_headers, primary_group_id, _expense(primary_member_id, "Alquiler"))
    _mark_group_deleted(primary_group_id)
    r = client.get(
        "/api/v1/search/expenses", params={"q": "alquiler", "groupId": primary_group_id}, headers=auth_headers
    )
    assert r.status_code == 403


def test_general_search_never_returns_expenses_of_a_deleted_group(
    client, auth_headers, primary_member_id, primary_group_id
):
    _post(client, auth_headers, primary_group_id, _expense(primary_member_id, "Alquiler"))
    _mark_group_deleted(primary_group_id)
    assert _search(client, auth_headers, "alquiler")["results"] == []


def test_another_members_personal_group_is_forbidden(client, auth_headers):
    stranger = _other_user(client)
    r = client.get("/api/v1/personal/group", headers=stranger)
    assert r.status_code == 200, r.text
    stranger_personal_group_id = r.json()["data"]["id"]

    r = client.get(
        "/api/v1/search/expenses",
        params={"q": "algo", "groupId": stranger_personal_group_id},
        headers=auth_headers,
    )
    assert r.status_code == 403


def test_your_share_is_null_when_split_participants_left_the_group(
    client, auth_headers, primary_member_id, primary_group_id
):
    ghost = client.post(
        f"/api/v1/groups/{primary_group_id}/members", json={"name": "Ghost"}, headers=auth_headers
    ).json()["data"]["memberId"]
    _post(
        client,
        auth_headers,
        primary_group_id,
        _expense(
            primary_member_id,
            "Regalo del que se fue",
            amount=1000.0,
            splitStrategy={"type": "equal", "participant_ids": [ghost]},
        ),
    )
    with SessionLocal() as session:
        session.execute(
            text("DELETE FROM group_memberships WHERE group_id = :g AND member_id = :m"),
            {"g": primary_group_id, "m": ghost},
        )
        session.commit()

    results = _search(client, auth_headers, "regalo")["results"]
    assert len(results) == 1
    assert results[0]["yourShare"] is None


def test_amount_matches_the_total_of_a_credit_purchase(client, auth_headers, primary_member_id, primary_group_id):
    _post(
        client,
        auth_headers,
        primary_group_id,
        _expense(primary_member_id, "Notebook", amount=300000.0, paymentType="credit", installments=3),
    )
    results = _search(client, auth_headers, "300000")["results"]
    assert len(results) == 3
    assert all(r["amount"] == 100000.0 for r in results)
    assert sorted(r["installmentNo"] for r in results) == [1, 2, 3]


def _recurring_group_template(client, headers, group_id, payer_id, description, start=(2026, 1), amount=1000.0):
    r = client.post(
        f"/api/v1/groups/{group_id}/expenses/recurring/",
        json={
            "description": description,
            "amount": amount,
            "category": "servicios",
            "payerId": payer_id,
            "paymentType": "debit",
            "splitStrategy": {"type": "equal"},
            "startYear": start[0],
            "startMonth": start[1],
        },
        headers=headers,
    )
    assert r.status_code == 201, r.text
    return r.json()["data"]


def _materialize_group_months(client, headers, group_id, year, months):
    for month in months:
        r = client.get(f"/api/v1/groups/{group_id}/shares/{year}/{month:02d}", headers=headers)
        assert r.status_code == 200, r.text


def test_recurring_group_expense_rows_share_recurring_template_id(
    client, auth_headers, primary_member_id, primary_group_id
):
    template = _recurring_group_template(client, auth_headers, primary_group_id, primary_member_id, "Alquiler depto")
    _materialize_group_months(client, auth_headers, primary_group_id, 2026, [1, 2, 3, 4])

    results = _search(client, auth_headers, "alquiler")["results"]
    assert len(results) == 4
    assert {r["recurringTemplateId"] for r in results} == {template["id"]}
    assert sorted(r["periodMonth"] for r in results) == [1, 2, 3, 4]


def test_non_recurring_expense_has_null_recurring_template_id(
    client, auth_headers, primary_member_id, primary_group_id
):
    _post(client, auth_headers, primary_group_id, _expense(primary_member_id, "Pan"))
    _post(
        client,
        auth_headers,
        primary_group_id,
        _expense(primary_member_id, "Pancho cuotas", amount=300.0, paymentType="credit", installments=3),
    )
    results = _search(client, auth_headers, "pan")["results"]
    assert len(results) == 4
    assert all(r["recurringTemplateId"] is None for r in results)


def test_recurring_template_counts_as_one_purchase_toward_the_cap(
    client, auth_headers, primary_member_id, primary_group_id
):
    for i in range(49):
        _post(
            client,
            auth_headers,
            primary_group_id,
            _expense(primary_member_id, f"Kiosco rec {i}", amount=1.0 + i, when="2025-05-10"),
        )
    _recurring_group_template(client, auth_headers, primary_group_id, primary_member_id, "Kiosco rec mensual")
    _materialize_group_months(client, auth_headers, primary_group_id, 2026, [1, 2, 3, 4])

    data = _search(client, auth_headers, "kiosco rec")
    assert len(data["results"]) == 53
    assert data["hasMore"] is False


def test_recurring_template_ranks_by_its_latest_occurrence(client, auth_headers, primary_member_id, primary_group_id):
    # 50 simple purchases dated between the recurring's first and last occurrence: the recurring
    # (latest occurrence 2026-04-01) must stay inside the cap, and an older simple one drops out.
    for i in range(50):
        _post(
            client,
            auth_headers,
            primary_group_id,
            _expense(primary_member_id, f"Kiosco rank {i}", amount=1.0 + i, when="2026-02-10"),
        )
    template = _recurring_group_template(client, auth_headers, primary_group_id, primary_member_id, "Kiosco rank mes")
    _materialize_group_months(client, auth_headers, primary_group_id, 2026, [1, 2, 3, 4])

    data = _search(client, auth_headers, "kiosco rank")
    assert data["hasMore"] is True
    recurring_rows = [r for r in data["results"] if r["recurringTemplateId"] == template["id"]]
    assert len(recurring_rows) == 4
    assert len(data["results"]) == 49 + 4


def _personal_fixed_template(client, headers, label, start=(2026, 1), amount=20000.0):
    client.get("/api/v1/personal/group", headers=headers)
    r = client.post(
        "/api/v1/personal/expenses/recurring",
        json={
            "label": label,
            "amount": amount,
            "categoryName": "salud",
            "startYear": start[0],
            "startMonth": start[1],
        },
        headers=headers,
    )
    assert r.status_code == 201, r.text
    return r.json()["data"]


def test_personal_fixed_rows_share_recurring_template_id(client, auth_headers):
    template = _personal_fixed_template(client, auth_headers, "Prepaga fija")
    for month in (1, 2, 3):
        client.get(f"/api/v1/personal/ledger/2026/{month}", headers=auth_headers)  # materializes

    results = _search(client, auth_headers, "prepaga")["results"]
    assert len(results) == 3
    assert all(r["kind"] == "recurring_personal" for r in results)
    assert {r["recurringTemplateId"] for r in results} == {template["id"]}


def test_personal_fixed_template_counts_as_one_purchase(client, auth_headers, primary_member_id):
    personal_group_id = client.get("/api/v1/personal/group", headers=auth_headers).json()["data"]["id"]
    for i in range(49):
        _post(
            client,
            auth_headers,
            personal_group_id,
            _expense(primary_member_id, f"Kiosco fijo {i}", amount=1.0 + i, when="2025-05-10"),
        )
    _personal_fixed_template(client, auth_headers, "Kiosco fijo mensual")
    for month in (1, 2, 3):
        client.get(f"/api/v1/personal/ledger/2026/{month}", headers=auth_headers)

    data = _search(client, auth_headers, "kiosco fijo")
    assert len(data["results"]) == 52
    assert data["hasMore"] is False


# --- Ingresos -------------------------------------------------------------------------------------


def _variable_income(client, headers, label, amount, year=2026, month=5, currency="ARS"):
    r = client.post(
        "/api/v1/personal/income/variable",
        json={"label": label, "amount": amount, "year": year, "month": month, "currency": currency},
        headers=headers,
    )
    assert r.status_code == 201, r.text
    return r.json()["data"]


def _recurring_income(client, headers, label, amount, start_year=2026, start_month=1):
    r = client.post(
        "/api/v1/personal/income/recurring",
        json={"label": label, "amount": amount, "startYear": start_year, "startMonth": start_month},
        headers=headers,
    )
    assert r.status_code == 201, r.text
    return r.json()["data"]


def _open_months(client, headers, months, year=2026):
    for month in months:
        client.get(f"/api/v1/personal/ledger/{year}/{month}", headers=headers)  # materializes


def test_finds_variable_income_by_label(client, auth_headers):
    income = _variable_income(client, auth_headers, "Freelance diseño", 150000.0)
    [row] = _search(client, auth_headers, "freelance")["results"]
    assert row["kind"] == "income"
    assert row["id"] == income["id"]
    assert row["description"] == "Freelance diseño"
    assert row["date"] is None
    assert (row["periodYear"], row["periodMonth"]) == (2026, 5)
    assert row["recurringTemplateId"] is None
    assert row["parentExpenseId"] is None
    assert row["yourShare"] is None
    assert row["periodSettled"] is None
    assert row["groupType"] == "personal"
    assert row["payerName"] == "Tester"
    assert row["amount"] == 150000.0
    assert row["currency"] == "ARS"


def test_income_matches_without_accents(client, auth_headers):
    _variable_income(client, auth_headers, "Bonificación anual", 80000.0)
    assert [r["description"] for r in _search(client, auth_headers, "bonificacion")["results"]] == [
        "Bonificación anual"
    ]


def test_finds_income_and_expense_by_exact_amount(client, auth_headers, primary_member_id, primary_group_id):
    _variable_income(client, auth_headers, "Venta bici", 150000.0)
    _variable_income(client, auth_headers, "Venta casco", 15000.0)
    _post(client, auth_headers, primary_group_id, _expense(primary_member_id, "Heladera", amount=150000.0))
    results = _search(client, auth_headers, "150.000")["results"]
    assert sorted(r["kind"] for r in results) == ["expense", "income"]
    assert {r["description"] for r in results} == {"Venta bici", "Heladera"}


def test_income_amount_matches_in_its_own_currency(client, auth_headers):
    _variable_income(client, auth_headers, "Consultoría", 1000.0, currency="USD")
    [row] = _search(client, auth_headers, "1000")["results"]
    assert row["kind"] == "income"
    assert row["currency"] == "USD"


def test_recurring_income_months_share_recurring_template_id(client, auth_headers):
    template = _recurring_income(client, auth_headers, "Sueldo", 900000.0)
    _open_months(client, auth_headers, (1, 2, 3))
    results = _search(client, auth_headers, "sueldo")["results"]
    assert len(results) == 3
    assert all(r["kind"] == "income" for r in results)
    assert {r["recurringTemplateId"] for r in results} == {template["id"]}
    assert sorted(r["periodMonth"] for r in results) == [1, 2, 3]


def test_recurring_income_template_counts_as_one_purchase(client, auth_headers, primary_member_id):
    personal_group_id = client.get("/api/v1/personal/group", headers=auth_headers).json()["data"]["id"]
    for i in range(49):
        _post(
            client,
            auth_headers,
            personal_group_id,
            _expense(primary_member_id, f"Kiosco ingreso {i}", amount=1.0 + i, when="2025-05-10"),
        )
    _recurring_income(client, auth_headers, "Kiosco ingreso mensual", 5000.0)
    _open_months(client, auth_headers, (1, 2, 3))

    data = _search(client, auth_headers, "kiosco ingreso")
    assert len(data["results"]) == 52
    assert data["hasMore"] is False


def test_owner_name_term_matches_own_income(client, auth_headers):
    _variable_income(client, auth_headers, "Sueldo", 900000.0)
    assert [r["description"] for r in _search(client, auth_headers, "sueldo tester")["results"]] == ["Sueldo"]
    # Sólo el nombre del dueño: trae todos sus ingresos, como con los fijos personales.
    assert [r["kind"] for r in _search(client, auth_headers, "tester")["results"]] == ["income"]


def test_never_returns_another_members_income(client, auth_headers):
    stranger = _other_user(client)
    _variable_income(client, stranger, "Sueldo secreto", 777000.0)
    assert _search(client, auth_headers, "secreto")["results"] == []
    assert _search(client, auth_headers, "777.000")["results"] == []
    assert len(_search(client, stranger, "secreto")["results"]) == 1


def test_group_scope_excludes_incomes(client, auth_headers, primary_group_id):
    _variable_income(client, auth_headers, "Reintegro", 4321.0)
    assert _search(client, auth_headers, "4321", group_id=primary_group_id)["results"] == []
    assert len(_search(client, auth_headers, "4321")["results"]) == 1
