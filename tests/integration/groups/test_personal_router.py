"""Integration tests for the /personal/* router."""

import datetime


def test_personal_group_created_on_first_access(client, auth_headers):
    """GET /personal/group creates the personal group if it doesn't exist."""
    r = client.get("/api/v1/personal/group", headers=auth_headers)
    assert r.status_code == 200
    data = r.json()["data"]
    assert data["groupType"] == "personal"
    assert data["name"] == "Personal"
    assert len(data["members"]) == 1


def test_personal_group_idempotent(client, auth_headers):
    """Calling GET /personal/group twice returns the same group."""
    r1 = client.get("/api/v1/personal/group", headers=auth_headers)
    r2 = client.get("/api/v1/personal/group", headers=auth_headers)
    assert r1.json()["data"]["id"] == r2.json()["data"]["id"]


def test_personal_group_not_in_groups_list(client, auth_headers):
    """Personal group does NOT appear in GET /groups/."""
    client.get("/api/v1/personal/group", headers=auth_headers)  # create it
    r = client.get("/api/v1/groups/", headers=auth_headers)
    types = [g["groupType"] for g in r.json()["data"]]
    assert "personal" not in types


def test_create_and_list_recurring_income(client, auth_headers):
    """Can create and list a recurring income template."""
    client.get("/api/v1/personal/group", headers=auth_headers)  # ensure personal group exists
    today = datetime.date.today()
    r = client.post(
        "/api/v1/personal/income/recurring",
        json={"label": "Sueldo", "amount": 1000.0, "startYear": today.year, "startMonth": today.month},
        headers=auth_headers,
    )
    assert r.status_code == 201
    assert r.json()["data"]["label"] == "Sueldo"
    assert r.json()["data"]["amount"] == 1000.0
    assert r.json()["data"]["active"] is True

    r2 = client.get("/api/v1/personal/income/recurring", headers=auth_headers)
    assert r2.status_code == 200
    assert len(r2.json()["data"]) == 1


def test_ledger_shows_income(client, auth_headers):
    """After creating a salary, GET /personal/ledger/{year}/{month} shows total_income."""
    today = datetime.date.today()
    client.post(
        "/api/v1/personal/income/recurring",
        json={"label": "Sueldo", "amount": 1500.0, "startYear": today.year, "startMonth": today.month},
        headers=auth_headers,
    )
    r = client.get(f"/api/v1/personal/ledger/{today.year}/{today.month}", headers=auth_headers)
    assert r.status_code == 200
    data = r.json()["data"]
    assert data["totalIncome"] == 1500.0
    assert data["projectedBalance"] == 1500.0
    assert data["pendingSettlementsTotal"] == 0.0


def test_ledger_mirrors_shared_expense_as_pending(client, auth_headers):
    """An expense in a shared 2-member group appears as a pending mirrored share."""
    today = datetime.date.today()

    # Register a second member
    r = client.post(
        "/api/v1/auth/register",
        json={
            "name": "Bob",
            "telephone": "5499911112222",
            "email": "bob@example.com",
            "password": "secret123",
        },
    )
    assert r.status_code == 200

    # Create a shared group (owned by primary tester)
    r = client.post("/api/v1/groups/", json={"name": "Shared Group"}, headers=auth_headers)
    assert r.status_code == 201, r.text
    group_id = r.json()["data"]["id"]

    # Get primary member id
    r = client.get("/api/v1/members/me", headers=auth_headers)
    primary_id = r.json()["data"]["id"]

    # Invite Bob by email (legacy auto-accept)
    r = client.post(
        f"/api/v1/groups/{group_id}/members/invite",
        json={"email": "bob@example.com"},
        headers=auth_headers,
    )
    assert r.status_code == 204, r.text

    # Add an expense: $200 split equally between 2 members
    r = client.post(
        f"/api/v1/groups/{group_id}/expenses/",
        json={
            "description": "Dinner",
            "amount": 200.0,
            "date": str(today),
            "category": {"name": "salidas"},
            "payerId": primary_id,
            "paymentType": "debit",
            "installments": 1,
            "splitStrategy": {"type": "equal"},
        },
        headers=auth_headers,
    )
    assert r.status_code == 201, r.text

    # Check the ledger — should have a pending mirrored share of $100
    r = client.get(f"/api/v1/personal/ledger/{today.year}/{today.month}", headers=auth_headers)
    assert r.status_code == 200
    data = r.json()["data"]
    assert data["totalSharesPending"] == 100.0
    assert data["totalSharesRealized"] == 0.0
    assert len(data["mirroredShares"]) == 1
    assert data["mirroredShares"][0]["status"] == "pending"
    assert data["mirroredShares"][0]["shareAmount"] == 100.0
    assert data["mirroredShares"][0]["sourceGroupId"] == group_id


def test_cannot_invite_to_personal_group(client, auth_headers):
    """Invitations to a personal group are rejected."""
    r = client.get("/api/v1/personal/group", headers=auth_headers)
    personal_group_id = r.json()["data"]["id"]

    r = client.post(
        f"/api/v1/groups/{personal_group_id}/invitations",
        json={"name": "Bob", "channel": "email", "contact": "bob@example.com"},
        headers=auth_headers,
    )
    assert r.status_code == 400


def test_update_recurring_income(client, auth_headers):
    """PATCH updates label/amount and re-syncs current month."""
    today = datetime.date.today()
    r = client.post(
        "/api/v1/personal/income/recurring",
        json={"label": "Old Salary", "amount": 800.0, "startYear": today.year, "startMonth": today.month},
        headers=auth_headers,
    )
    income_id = r.json()["data"]["id"]

    client.patch(
        f"/api/v1/personal/income/recurring/{income_id}",
        json={"amount": 1200.0},
        headers=auth_headers,
    )

    r = client.get(f"/api/v1/personal/ledger/{today.year}/{today.month}", headers=auth_headers)
    assert r.json()["data"]["totalIncome"] == 1200.0


def test_variable_income_crud(client, auth_headers):
    """Can create, list, update, and delete variable income."""
    today = datetime.date.today()
    r = client.post(
        "/api/v1/personal/income/variable",
        json={
            "year": today.year,
            "month": today.month,
            "label": "Freelance",
            "amount": 300.0,
        },
        headers=auth_headers,
    )
    assert r.status_code == 201
    instance_id = r.json()["data"]["id"]

    r = client.get(
        f"/api/v1/personal/income/variable/{today.year}/{today.month}",
        headers=auth_headers,
    )
    assert len(r.json()["data"]) == 1

    client.patch(
        f"/api/v1/personal/income/variable/{instance_id}",
        json={"amount": 350.0},
        headers=auth_headers,
    )
    r = client.get(f"/api/v1/personal/ledger/{today.year}/{today.month}", headers=auth_headers)
    assert r.json()["data"]["totalIncome"] == 350.0

    client.delete(
        f"/api/v1/personal/income/variable/{instance_id}",
        headers=auth_headers,
    )
    r = client.get(
        f"/api/v1/personal/income/variable/{today.year}/{today.month}",
        headers=auth_headers,
    )
    assert len(r.json()["data"]) == 0


# --- Income dates and similar incomes ---


def _create_income(client, headers, **overrides):
    body = {"year": 2026, "month": 11, "label": "Freelance logo", "amount": 20000.0, "incomeDate": "2026-11-15"}
    r = client.post("/api/v1/personal/income/variable", json={**body, **overrides}, headers=headers)
    assert r.status_code == 201, r.text
    return r.json()["data"]


def _similar(client, headers, **overrides):
    params = {"date": "2026-11-15", "amount": 20000.0, "label": "Freelance logo", **overrides}
    r = client.get("/api/v1/personal/income/similar", params=params, headers=headers)
    assert r.status_code == 200, r.text
    return [i["id"] for i in r.json()["data"]]


def test_income_date_decides_the_month(client, auth_headers):
    """The date wins over year/month, and the ledger carries it."""
    income = _create_income(client, auth_headers, incomeDate="2026-10-31")
    assert (income["year"], income["month"], income["incomeDate"]) == (2026, 10, "2026-10-31")
    ledger = client.get("/api/v1/personal/ledger/2026/10", headers=auth_headers).json()["data"]
    assert ledger["incomes"][0]["incomeDate"] == "2026-10-31"


def test_income_without_date_is_today_or_undated(client, auth_headers, monkeypatch):
    """Older clients send only the month."""
    monkeypatch.setattr(
        "template.service_layer.income_dates.today_in_buenos_aires", lambda: datetime.date(2026, 11, 20)
    )
    assert _create_income(client, auth_headers, incomeDate=None)["incomeDate"] == "2026-11-20"
    assert _create_income(client, auth_headers, incomeDate=None, month=9)["incomeDate"] is None


def test_editing_the_date_moves_the_income(client, auth_headers):
    """Changing the day to another month moves the entry; omitting it leaves it alone."""
    income = _create_income(client, auth_headers)
    url = f"/api/v1/personal/income/variable/{income['id']}"
    kept = client.patch(url, json={"amount": 1.0}, headers=auth_headers).json()["data"]
    assert kept["incomeDate"] == "2026-11-15"
    moved = client.patch(url, json={"incomeDate": "2026-12-02"}, headers=auth_headers).json()["data"]
    assert (moved["year"], moved["month"], moved["incomeDate"]) == (2026, 12, "2026-12-02")
    assert client.get("/api/v1/personal/ledger/2026/11", headers=auth_headers).json()["data"]["totalIncome"] == 0


def test_recurring_income_cannot_take_a_date(client, auth_headers):
    """A recurring snapshot is identified by its month."""
    client.post(
        "/api/v1/personal/income/recurring",
        json={"label": "Sueldo", "amount": 1000.0, "startYear": 2026, "startMonth": 11},
        headers=auth_headers,
    )
    snapshot = client.get("/api/v1/personal/ledger/2026/11", headers=auth_headers).json()["data"]["incomes"][0]
    assert snapshot["incomeDate"] is None
    r = client.patch(
        f"/api/v1/personal/income/variable/{snapshot['id']}", json={"incomeDate": "2026-12-02"}, headers=auth_headers
    )
    assert r.status_code == 400


def test_similar_incomes(client, auth_headers):
    """Same amount and currency, plus same day or same label within the month."""
    income = _create_income(client, auth_headers)
    assert _similar(client, auth_headers) == [income["id"]]
    assert _similar(client, auth_headers, label="Otro") == [income["id"]]  # same day
    assert _similar(client, auth_headers, date="2026-11-02", label=" freelance LOGO ") == [income["id"]]  # same label
    assert not _similar(client, auth_headers, date="2026-11-02", label="Otro")
    assert not _similar(client, auth_headers, date="2026-12-15")
    assert not _similar(client, auth_headers, amount=25000)
    assert not _similar(client, auth_headers, currency="USD")


def test_similar_incomes_sees_recurring_in_an_unopened_month(client, auth_headers):
    """The recurring row of a month nobody opened yet still counts."""
    client.post(
        "/api/v1/personal/income/recurring",
        json={"label": "Sueldo", "amount": 1000.0, "startYear": 2026, "startMonth": 11},
        headers=auth_headers,
    )
    assert len(_similar(client, auth_headers, date="2027-01-02", label="sueldo", amount=1000)) == 1


def test_similar_incomes_allow_a_small_amount_margin(client, auth_headers):
    """5% when the label matches, 1% when only the day does."""
    client.post(
        "/api/v1/personal/income/variable",
        json={"year": 2026, "month": 11, "label": "Freelance", "amount": 100.0, "incomeDate": "2026-11-15"},
        headers=auth_headers,
    )
    assert len(_similar(client, auth_headers, date="2026-11-20", label="freelance", amount=96)) == 1
    assert _similar(client, auth_headers, date="2026-11-20", label="freelance", amount=94) == []
    assert len(_similar(client, auth_headers, date="2026-11-15", label="otro", amount=99.99)) == 1
    assert _similar(client, auth_headers, date="2026-11-15", label="otro", amount=97) == []


def test_similar_incomes_are_private(client, auth_headers):
    """Someone else's incomes never show up."""
    _create_income(client, auth_headers)
    client.post("/api/v1/auth/register", json={"name": "Otra", "email": "otra@example.com", "password": "secret123"})
    token = client.post("/api/v1/auth/token", data={"username": "otra@example.com", "password": "secret123"}).json()
    assert not _similar(client, {"Authorization": f"Bearer {token['access_token']}"})
