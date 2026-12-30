"""Second version of the shortcut: it sends back the text tapped, and maybe a new description."""

import threading
from datetime import date
from unittest.mock import patch

from fastapi import BackgroundTasks
from sqlalchemy import text

from template.adapters.database import SessionLocal
from template.adapters.repositories import MemberRepository
from template.service_layer.image_expense_parser import (
    NoExpenseInImage,
    ParsedImageExpense,
)
from template.service_layer.quick_capture_service import QuickCaptureService

PARSER = "template.service_layer.expense_draft_service.parse_image_expense"
PUSH = "template.service_layer.push_service.PushService.send_if_subscribed"
SUGGEST = "template.service_layer.quick_capture_service.suggest_category"
URL = "/api/v1/quick-capture"
EDIT = "✏️ Cambiar la descripción"


def _headers(client, auth_headers) -> dict:
    token = client.post("/api/v1/members/me/shortcut-token", headers=auth_headers).json()["data"]["token"]
    return {"Authorization": f"Bearer {token}"}


def _capture(client, headers) -> dict:
    parsed = ParsedImageExpense(
        amount=5000.0,
        description="alias.inventado.mp",
        category="otros",
        expense_date=date(2026, 11, 10),
        payment_type="debit",
        confidence="high",
        installments=1,
        currency="ARS",
    )
    with patch(PARSER, return_value=parsed):
        r = client.post(URL, files={"file": ("shot.png", b"\x89PNG\r\n\x1a\nfake", "image/png")}, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()["data"]


def _choose(client, headers, draft_id, option, description=None):
    return client.post(f"{URL}/{draft_id}/choose", json={"option": option, "description": description}, headers=headers)


def _rows(sql: str, **params):
    with SessionLocal() as session:
        return session.execute(text(sql), params).all()


def test_capture_offers_the_menu_ready_to_show(client, auth_headers, primary_group_id):
    data = _capture(client, _headers(client, auth_headers))

    groups = ["Test Group · $5.000 c/u", "Personal · todo tuyo"]
    assert data["options"] == [*groups, EDIT, "Editar en la app", "Cancelar"]
    assert data["optionsAfterEdit"] == [*groups, "Editar en la app", "Cancelar"]
    assert data["description"] == "alias.inventado.mp"
    assert data["prompt"] == data["summary"]
    # The first version of the shortcut loops over these: it must not see the new option.
    assert [a["label"] for a in data["actions"]] == [*groups, "Editar en la app", "Cancelar"]


def test_choosing_a_group_creates_the_expense_with_the_new_description(client, auth_headers, primary_group_id):
    headers = _headers(client, auth_headers)
    data = _capture(client, headers)

    r = _choose(client, headers, data["draftId"], data["options"][0], "  Zapatillas  usadas ")

    assert r.json()["data"]["message"] == "Gasto creado · $5.000 · 📦 Otros · Test Group"
    assert _rows("SELECT description, group_id FROM expenses") == [("Zapatillas usadas", primary_group_id)]


def test_blank_description_keeps_what_was_read(client, auth_headers, primary_group_id):
    headers = _headers(client, auth_headers)
    data = _capture(client, headers)

    _choose(client, headers, data["draftId"], "Personal · todo tuyo", "")

    assert _rows("SELECT description FROM expenses") == [("alias.inventado.mp",)]


def test_edit_in_app_keeps_the_new_description_in_the_draft(client, auth_headers, primary_group_id):
    headers = _headers(client, auth_headers)
    data = _capture(client, headers)

    r = _choose(client, headers, data["draftId"], "Editar en la app", "Zapatillas")

    assert r.json()["data"]["message"] == "Guardado en borradores"
    assert _rows("SELECT description, status FROM expense_drafts") == [("Zapatillas", "pending")]
    assert not _rows("SELECT id FROM expenses")


def test_cancel_discards_the_draft(client, auth_headers, primary_group_id):
    headers = _headers(client, auth_headers)
    data = _capture(client, headers)

    assert _choose(client, headers, data["draftId"], "Cancelar").json()["data"]["message"] == "Descartado"
    assert _rows("SELECT status, image FROM expense_drafts") == [("discarded", None)]


def test_choosing_twice_creates_one_expense_and_says_so(client, auth_headers, primary_group_id):
    headers = _headers(client, auth_headers)
    data = _capture(client, headers)

    _choose(client, headers, data["draftId"], data["options"][0])
    second = _choose(client, headers, data["draftId"], data["options"][0])

    assert second.status_code == 200
    assert second.json()["data"]["message"] == "Ese borrador ya se resolvió"
    assert len(_rows("SELECT id FROM expenses")) == 1


def test_unknown_option_creates_nothing(client, auth_headers, primary_group_id):
    headers = _headers(client, auth_headers)
    data = _capture(client, headers)

    r = _choose(client, headers, data["draftId"], "Otro grupo · $1 c/u")

    assert "ya no está disponible" in r.json()["data"]["message"]
    assert _rows("SELECT status FROM expense_drafts") == [("pending",)]


def test_settled_month_says_why_and_keeps_the_draft_described(client, auth_headers, primary_group_id):
    headers = _headers(client, auth_headers)
    data = _capture(client, headers)
    me = client.get("/api/v1/members/me", headers=auth_headers).json()["data"]["id"]
    client.post(
        f"/api/v1/groups/{primary_group_id}/expenses/",
        json={
            "description": "Otro",
            "amount": 1,
            "date": "2026-11-01",
            "category": {"name": "otros"},
            "payerId": me,
            "paymentType": "debit",
            "installments": 1,
            "splitStrategy": {"type": "equal"},
        },
        headers=auth_headers,
    )
    client.post(f"/api/v1/groups/{primary_group_id}/shares/settle/2026/11", headers=auth_headers)

    r = _choose(client, headers, data["draftId"], data["options"][0], "Zapatillas")

    assert "saldado" in r.json()["data"]["message"]
    assert _rows("SELECT description, status FROM expense_drafts") == [("Zapatillas", "pending")]


def test_someone_elses_draft_is_not_found(client, auth_headers, primary_group_id):
    data = _capture(client, _headers(client, auth_headers))
    client.post(
        "/api/v1/auth/register",
        json={"name": "Otra", "email": "otra@example.com", "password": "secret123"},
    )
    login = client.post("/api/v1/auth/token", data={"username": "otra@example.com", "password": "secret123"}).json()
    other = _headers(client, {"Authorization": f"Bearer {login['access_token']}"})

    assert _choose(client, other, data["draftId"], "Cancelar").status_code == 404


def test_a_label_keeps_meaning_the_same_group_when_the_ranking_moves(client, auth_headers, primary_group_id):
    """Same name and size: the menu offers the most used one, and then the other one takes over."""
    headers = _headers(client, auth_headers)
    me = client.get("/api/v1/members/me", headers=auth_headers).json()["data"]["id"]
    twin = client.post("/api/v1/groups/", json={"name": "Test Group"}, headers=auth_headers).json()["data"]["id"]

    def use(group_id, times):
        for n in range(times):
            r = client.post(
                f"/api/v1/groups/{group_id}/expenses/",
                json={
                    "description": f"Uso {n}",
                    "amount": 10 + n,
                    "date": date.today().isoformat(),
                    "category": {"name": "otros"},
                    "payerId": me,
                    "paymentType": "debit",
                    "installments": 1,
                    "splitStrategy": {"type": "equal"},
                },
                headers=auth_headers,
            )
            assert r.status_code == 201, r.text

    use(twin, 1)
    data = _capture(client, headers)
    assert data["options"][0] == "Test Group · $5.000 c/u (2)"
    use(primary_group_id, 3)

    _choose(client, headers, data["draftId"], data["options"][0], "Zapatillas")

    assert _rows("SELECT group_id FROM expenses WHERE description = 'Zapatillas'") == [(twin,)]


def test_two_choices_at_once_create_one_expense(client, auth_headers, primary_group_id):
    """The loser read the draft as pending before waiting for the lock: it must look again."""
    data = _capture(client, _headers(client, auth_headers))
    both_read = threading.Barrier(2)
    original = QuickCaptureService._group_for_label  # pylint: disable=protected-access

    def together(self, *args):
        group_id = original(self, *args)
        both_read.wait(timeout=10)
        return group_id

    messages = []

    def choose():
        with SessionLocal() as session:
            member = MemberRepository(session).get_member_by_email("tester@example.com")
            service = QuickCaptureService(session)
            messages.append(service.choose(member, data["draftId"], data["options"][0], "", BackgroundTasks()))

    with patch.object(QuickCaptureService, "_group_for_label", together):
        threads = [threading.Thread(target=choose) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)

    assert sorted(messages) == ["Ese borrador ya se resolvió", "Gasto creado · $5.000 · Test Group"]
    assert len(_rows("SELECT id FROM expenses")) == 1


def test_a_picture_without_an_expense_is_discarded_without_push(client, auth_headers, primary_group_id):
    """An accidental double tap: the reader answered, and there is nothing to keep."""
    headers = _headers(client, auth_headers)
    with patch(PARSER, side_effect=NoExpenseInImage("nothing")), patch(PUSH) as push:
        r = client.post(URL, files={"file": ("shot.png", b"\x89PNG\r\n\x1a\nfake", "image/png")}, headers=headers)

    data = r.json()["data"]
    assert (data["status"], data["actions"], data["options"]) == ("no_expense", [], [])
    assert data["message"] == "No vi ningún gasto en la captura. No se guardó nada"
    push.assert_not_called()
    assert _rows("SELECT status, image FROM expense_drafts") == [("discarded", None)]


def test_saving_for_later_from_the_app_keeps_any_picture(client, auth_headers):
    with patch(PARSER, side_effect=NoExpenseInImage("nothing")):
        r = client.post(
            "/api/v1/drafts",
            files={"file": ("shot.png", b"\x89PNG\r\n\x1a\nfake", "image/png")},
            headers=auth_headers,
        )
    assert r.status_code == 201, r.text
    assert _rows("SELECT status FROM expense_drafts") == [("pending",)]


def test_a_new_description_brings_its_category(client, auth_headers, primary_group_id):
    headers = _headers(client, auth_headers)
    data = _capture(client, headers)

    with patch(SUGGEST, return_value="salud") as suggest:
        r = _choose(client, headers, data["draftId"], data["options"][0], "Farmacia")

    assert suggest.call_args.args[0] == "Farmacia"
    assert r.json()["data"]["message"] == "Gasto creado · $5.000 · 💊 Salud · Test Group"
    assert _rows("SELECT description, category FROM expenses") == [("Farmacia", "salud")]


def test_the_category_read_stays_when_the_description_says_nothing(client, auth_headers, primary_group_id):
    headers = _headers(client, auth_headers)
    with patch(SUGGEST, return_value=None):
        data = _capture(client, headers)
        _choose(client, headers, data["draftId"], data["options"][0], "Lo de ayer")
    assert _rows("SELECT description, category FROM expenses") == [("Lo de ayer", "otros")]


def test_the_model_is_only_asked_when_the_text_changed(client, auth_headers, primary_group_id):
    headers = _headers(client, auth_headers)
    with patch(SUGGEST) as suggest:
        for description in (None, "", " alias.inventado.mp "):
            data = _capture(client, headers)
            r = _choose(client, headers, data["draftId"], data["options"][0], description)
            assert r.json()["data"]["message"] == "Gasto creado · $5.000 · Test Group"
        _choose(client, headers, data["draftId"], data["options"][0], "Ya resuelto")
        other = _capture(client, headers)
        _choose(client, headers, other["draftId"], "Cancelar", "Farmacia")
    suggest.assert_not_called()


def test_edit_in_the_app_keeps_the_new_category(client, auth_headers, primary_group_id):
    headers = _headers(client, auth_headers)
    data = _capture(client, headers)
    with patch(SUGGEST, return_value="salud"):
        _choose(client, headers, data["draftId"], "Editar en la app", "Farmacia")
    assert _rows("SELECT description, category, status FROM expense_drafts") == [("Farmacia", "salud", "pending")]
