# pylint: disable=too-many-lines
"""wpp service"""

import asyncio
import json
import os
import time
from datetime import date, datetime
from typing import Any, Dict, List, Optional, Tuple

import requests

from template.adapters.repositories import (
    IncomeRepository,
    RecurringGroupExpenseRepository,
    RecurringPersonalExpenseRepository,
)
from template.domain.models.category import Category
from template.domain.models.enums import PaymentType
from template.domain.models.expense_manager import compute_debt_transfers
from template.domain.models.formatters import (
    format_amount_es,
    format_category_es,
    format_date_es,
    format_member_name_es,
    format_payment_type_es,
    month_name_es,
)
from template.domain.models.models import MonthlyShare
from template.domain.models.pdf_builder import ExpensePDF
from template.domain.schemas.expense import (
    CategorySchema,
    ExpenseCreate,
    RecurringGroupExpenseCreate,
    RecurringGroupExpenseUpdate,
    SplitStrategySchema,
)
from template.service_layer.expense_service import ExpenseService
from template.service_layer.image_expense_parser import (
    NoExpenseInImage,
    parse_image_expense,
)
from template.service_layer.income_dates import today_in_buenos_aires
from template.service_layer.member_service import MemberService
from template.service_layer.quick_expense_parser import parse_quick_expense
from template.service_layer.whatsapp_client import WhatsAppClient
from template.service_layer.whatsapp_switch import whatsapp_enabled


def obtener_mensaje_whatsapp(message: Dict[str, Any]) -> str:
    """get message"""
    if "type" not in message:
        text = "mensaje no reconocido"
        return text

    type_message = message["type"]
    if type_message == "text":
        text = message["text"]["body"]
    elif type_message == "button":
        text = message["button"]["text"]
    elif type_message == "interactive" and message["interactive"]["type"] == "list_reply":
        text = message["interactive"]["list_reply"]["title"]
    elif type_message == "interactive" and message["interactive"]["type"] == "button_reply":
        text = message["interactive"]["button_reply"]["title"]
    else:
        text = "mensaje no procesado"
    return text


def obtener_interactive_id_whatsapp(message: Dict[str, Any]) -> Optional[str]:
    """Return the interactive button/list reply ID, or None for plain text messages."""
    if message.get("type") == "interactive":
        interactive = message["interactive"]
        if interactive.get("type") == "button_reply":
            return interactive["button_reply"].get("id")
        if interactive.get("type") == "list_reply":
            return interactive["list_reply"].get("id")
    return None


def obtener_media_id(file_path: str) -> Tuple[str, int]:
    """get media id"""
    if not whatsapp_enabled():
        return "WhatsApp desactivado (WHATSAPP_ENABLED)", 503
    try:
        whatsapp_token = os.getenv("WHATSAPP_TOKEN")
        url = os.getenv("WHATSAPP_URL_MEDIA")

        if whatsapp_token is None:
            raise ValueError("WHATSAPP_TOKEN environment variable is not set")
        if url is None:
            raise ValueError("WHATSAPP_URL_MEDIA environment variable is not set")
        headers = {"Authorization": "Bearer " + whatsapp_token}

        with open(file_path, "rb") as file:
            files = {
                "file": (file_path, file, "application/pdf", {"Expires": "0"}),
            }
            upload_media = requests.post(
                url,
                data={
                    "messaging_product": "whatsapp",
                    "type": "application/pdf",
                },
                files=files,
                headers=headers,
                timeout=5,
            )
        if upload_media.status_code == 200:
            upload_media_data = upload_media.json()
            document_id = upload_media_data.get("id")
            print("document_id: ", document_id)
            return document_id, 200
        return "Error al enviar documento", upload_media.status_code
    except requests.exceptions.RequestException as e:
        return str(e), 403


def enviar_mensaje_whatsapp(data: str) -> Dict[str, Any]:
    """Send a pre-serialised message to Meta — the path notifications and invitations use.

    Refuses outright while WhatsApp is switched off. Callers check the switch too; this is the
    backstop so a forgotten check costs nothing instead of a paid conversation.
    """
    if not whatsapp_enabled():
        return {"detail": "no enviado: WhatsApp desactivado (WHATSAPP_ENABLED)"}
    try:
        whatsapp_token = os.getenv("WHATSAPP_TOKEN")
        whatsapp_url = os.getenv("WHATSAPP_URL")

        if whatsapp_token is None:
            raise ValueError("WHATSAPP_TOKEN environment variable is not set")
        if whatsapp_url is None:
            raise ValueError("WHATSAPP_URL environment variable is not set")

        headers = {"Content-Type": "application/json", "Authorization": "Bearer " + whatsapp_token}
        print("se envia ", data)
        response = requests.post(whatsapp_url, headers=headers, data=data, timeout=5)
        print("WhatsApp API response:", response.status_code, response.text)

        if response.status_code == 200:
            return {"detail": "mensaje enviado", "status_code": 200}
        return {"detail": "error al enviar mensaje", "status_code": response.status_code}
    except ValueError as e:
        return {"detail": "no enviado, value error: " + str(e)}
    except requests.exceptions.RequestException as e:
        return {"detail": "no enviado " + str(e)}


def text_message(number: str, text: str) -> str:
    """text message"""
    data = json.dumps(
        {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": number,
            "type": "text",
            "text": {"body": text},
        }
    )
    return data


def template_message(number: str, template_name: str, language: str, parametes: List[Dict[str, Any]]) -> str:
    """template message"""
    data = json.dumps(
        {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": number,
            "type": "template",
            "template": {
                "name": template_name,
                "language": {"code": language},
                "components": [{"type": "body", "parameters": parametes}],
            },
        }
    )
    return data


def button_reply_message(number: str, options: List[str], body: str, footer: str, sedd: str) -> str:
    """button reply message"""
    buttons = []
    for i, option in enumerate(options):
        buttons.append({"type": "reply", "reply": {"id": sedd + "_btn_" + str(i + 1), "title": option}})

    data = json.dumps(
        {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": number,
            "type": "interactive",
            "interactive": {
                "type": "button",
                "body": {"text": body},
                "footer": {"text": footer},
                "action": {"buttons": buttons},
            },
        }
    )
    return data


def list_reply_message(number: str, options: List[str], body: str, footer: str, sedd: str) -> str:
    """list reply"""
    rows = []
    for i, option in enumerate(options):
        rows.append({"id": sedd + "_row_" + str(i + 1), "title": option, "description": ""})

    data = json.dumps(
        {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": number,
            "type": "interactive",
            "interactive": {
                "type": "list",
                "body": {"text": body},
                "footer": {"text": footer},
                "action": {"button": "Ver Opciones", "sections": [{"title": "Secciones", "rows": rows}]},
            },
        }
    )
    return data


def member_select_message(number: str, options: List[str], body: str, footer: str, sedd: str) -> str:
    """Pick the right interactive payload based on option count.

    Meta caps interactive button replies at 3 options; for more, fall back to
    a list reply (capped at 10 rows).
    """
    if len(options) <= 3:
        return button_reply_message(number, options, body, footer, sedd)
    return list_reply_message(number, options, body, footer, sedd)


def group_selector_message(number: str, groups: List[Any]) -> str:
    """Build an interactive list for group selection (grp_<id> row IDs)."""
    rows = [{"id": f"grp_{g.id}", "title": g.name, "description": ""} for g in groups]
    return json.dumps(
        {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": number,
            "type": "interactive",
            "interactive": {
                "type": "list",
                "body": {"text": "¿Qué grupo elegís?"},
                "footer": {"text": "⚙️ Admin Gastos Compartidos ⚙️"},
                "action": {"button": "Ver Grupos", "sections": [{"title": "Mis Grupos", "rows": rows}]},
            },
        }
    )


def notification_message_with_buttons(number: str, body: str, app_url: str) -> str:
    """Interactive notification with a CTA URL button pointing to the web app.

    Used for expense created/updated/deleted notifications within the 24h window.
    """
    return json.dumps(
        {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": number,
            "type": "interactive",
            "interactive": {
                "type": "cta_url",
                "body": {"text": body},
                "footer": {"text": "⚙️ Jirens Shared Expenses"},
                "action": {
                    "name": "cta_url",
                    "parameters": {"display_text": "🌐 Ver en la App", "url": app_url},
                },
            },
        }
    )


def category_select_message(number: str) -> str:
    """Build a list_reply with cat_<name> IDs for category selection."""
    categories = Category.get_numbered_categories_with_emoji()
    rows = [
        {"id": f"cat_{name}", "title": f"{name.capitalize()} {emoji}", "description": ""}
        for _, name, emoji in categories
    ]
    data = json.dumps(
        {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": number,
            "type": "interactive",
            "interactive": {
                "type": "list",
                "body": {"text": "🏷️ ¿Cuál es la categoría del gasto?"},
                "footer": {"text": "⚙️ Admin Gastos Compartidos ⚙️"},
                "action": {"button": "Ver Categorías", "sections": [{"title": "Categorías", "rows": rows}]},
            },
        }
    )
    return data


def document_message(number: str, media_id: str, caption: str, filename: str) -> str:
    """document message"""
    data = json.dumps(
        {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": number,
            "type": "document",
            "document": {"id": media_id, "caption": caption, "filename": filename},
        }
    )
    return data


def image_message(url: str) -> str:
    """image message"""
    data = json.dumps(
        {"messaging_product": "whatsapp", "recipient_type": "individual", "type": "image", "image": {"link": url}}
    )
    return data


def sticker_message(number: str, sticker_id: str) -> str:
    """sticker message"""
    data = json.dumps(
        {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": number,
            "type": "sticker",
            "sticker": {"id": sticker_id},
        }
    )
    return data


def reply_reaction_message(number: str, message_id: str, emoji: str) -> str:
    """reply with reaction"""
    data = json.dumps(
        {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": number,
            "type": "reaction",
            "reaction": {"message_id": message_id, "emoji": emoji},
        }
    )
    return data


def reply_text_message(number: str, message_id: str, text: str) -> str:
    """reply text"""
    data = json.dumps(
        {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": number,
            "context": {"message_id": message_id},
            "type": "text",
            "text": {"body": text},
        }
    )
    return data


def mark_read_message(message_id: str) -> str:
    """clavar visto"""
    data = json.dumps({"messaging_product": "whatsapp", "status": "read", "message_id": message_id})
    return data


def update_member_last_chat(number: str, member_service: MemberService) -> None:
    """Update member's last WhatsApp chat datetime if member exists."""
    member = member_service.get_member_by_phone(number)
    if member:
        member_service.update_last_wpp_chat(number)
    else:
        print(f"Member with phone {number} not found")


def handle_cancel(
    number: str,
    estado_actual_usuario: Dict[str, Any],
    member_service: MemberService,
    groups: Optional[List[Any]] = None,
) -> Tuple[List[str], Dict[str, Any]]:
    """Abort any in-progress flow and return user to the main menu."""
    estado_actual_usuario = clean_estado_usuario(estado_actual_usuario)
    responses, estado_actual_usuario = handle_greetings(number, estado_actual_usuario, member_service, groups)
    cancel_notice = text_message(number, "❌ Operación cancelada.")
    return [cancel_notice] + responses, estado_actual_usuario


def _split_strategy_to_dict(strategy: "SplitStrategySchema") -> Dict[str, Any]:
    """Convert a SplitStrategySchema to the plain dict that expense_data['split_strategy'] uses."""
    payload: Dict[str, Any] = {"type": strategy.type}
    if strategy.type == "equal" and strategy.participant_ids is not None:
        payload["participant_ids"] = strategy.participant_ids
    elif strategy.type == "percentage" and strategy.percentages is not None:
        payload["percentages"] = strategy.percentages
    elif strategy.type == "exact" and strategy.amounts is not None:
        payload["amounts"] = strategy.amounts
    return payload


def handle_gastos_recurrentes(
    number: str,
    estado_actual_usuario: Dict[str, Any],
    recurring_repo: "RecurringGroupExpenseRepository",
    group_id: int,
) -> Tuple[List[str], Dict[str, Any]]:
    """List active recurring expense templates for the group and let the user pick one."""
    templates = recurring_repo.list_for_group(group_id, active_only=True)

    if not templates:
        estado_actual_usuario["estado"] = "inicial"
        return [text_message(number, "No tenés gastos recurrentes activos. 📋")], estado_actual_usuario

    options = [f"{t.description} (${format_amount_es(t.amount)}/mes)" for t in templates]
    msg = member_select_message(
        number,
        options,
        "📋 *Gastos recurrentes activos:*\n\nSeleccioná uno para editarlo o eliminarlo.",
        "⚙️ Admin Gastos Compartidos ⚙️",
        "sed_recur_mgmt",
    )
    estado_actual_usuario["expense_data"]["recurring_templates"] = [
        {"id": t.id, "description": t.description, "amount": t.amount} for t in templates
    ]
    estado_actual_usuario["estado"] = "esperando_seleccion_recurrente"
    return [msg], estado_actual_usuario


def handle_waiting_for_recurring_selection(
    number: str,
    estado_actual_usuario: Dict[str, Any],
    interactive_id: Optional[str],
) -> Tuple[List[str], Dict[str, Any]]:
    """User selected a recurring template; ask what to do with it."""
    templates = estado_actual_usuario["expense_data"].get("recurring_templates", [])
    if not templates:
        estado_actual_usuario["estado"] = "inicial"
        return [text_message(number, "No se encontraron gastos recurrentes. Volvé al inicio.")], estado_actual_usuario

    selected_index: Optional[int] = None
    if interactive_id:
        # button: sed_recur_mgmt_btn_N  /  list: sed_recur_mgmt_row_N  (1-indexed)
        for prefix in ("sed_recur_mgmt_btn_", "sed_recur_mgmt_row_"):
            if interactive_id.startswith(prefix):
                try:
                    selected_index = int(interactive_id[len(prefix) :]) - 1
                except ValueError:
                    pass
                break

    if selected_index is None or selected_index < 0 or selected_index >= len(templates):
        options = [f"{t['description']} (${format_amount_es(t['amount'])}/mes)" for t in templates]
        msg = member_select_message(
            number,
            options,
            "📋 *Gastos recurrentes activos:*\n\nSeleccioná uno para editarlo o eliminarlo.",
            "⚙️ Admin Gastos Compartidos ⚙️",
            "sed_recur_mgmt",
        )
        return [msg], estado_actual_usuario

    template = templates[selected_index]
    estado_actual_usuario["expense_data"]["selected_recurring_id"] = template["id"]
    estado_actual_usuario["expense_data"]["selected_recurring_description"] = template["description"]

    msg = button_reply_message(
        number,
        ["✏️ Editar", "🗑️ Eliminar", "↩️ Volver"],
        f"¿Qué querés hacer con *{template['description']}*?",
        "⚙️ Admin Gastos Compartidos ⚙️",
        "sed_recur_action",
    )
    estado_actual_usuario["estado"] = "esperando_accion_recurrente"
    return [msg], estado_actual_usuario


def handle_waiting_for_recurring_action(  # pylint: disable=too-many-arguments,too-many-positional-arguments,too-many-locals
    number: str,
    estado_actual_usuario: Dict[str, Any],
    text: str,
    interactive_id: Optional[str],
    recurring_repo: "RecurringGroupExpenseRepository",
    member_service: MemberService,
    groups: Optional[List[Any]] = None,
) -> Tuple[List[str], Dict[str, Any]]:
    """User chose to Edit, Delete or go Back for a recurring template."""
    text_lower = text.lower()
    is_edit = interactive_id == "sed_recur_action_btn_1" or "editar" in text_lower
    is_delete = interactive_id == "sed_recur_action_btn_2" or "eliminar" in text_lower
    is_back = interactive_id == "sed_recur_action_btn_3" or "volver" in text_lower

    if is_back or (not is_edit and not is_delete):
        responses, estado_actual_usuario = handle_cancel(number, estado_actual_usuario, member_service, groups or [])
        return responses, estado_actual_usuario

    if is_delete:
        description = estado_actual_usuario["expense_data"].get("selected_recurring_description", "este gasto")
        msg = button_reply_message(
            number,
            ["✅ Sí, eliminar", "❌ Cancelar"],
            f"¿Eliminar *{description}* desde este mes en adelante?",
            "⚙️ Admin Gastos Compartidos ⚙️",
            "sed_recur_del",
        )
        estado_actual_usuario["estado"] = "esperando_confirmacion_eliminar_recurrente"
        return [msg], estado_actual_usuario

    # Edit: load template data into expense_data and enter the field-edit flow
    template_id = estado_actual_usuario["expense_data"].get("selected_recurring_id")
    template = recurring_repo.get(template_id) if template_id is not None else None
    if template is None:
        estado_actual_usuario["estado"] = "inicial"
        return [text_message(number, "❌ No se encontró el gasto recurrente. Volvé al inicio.")], estado_actual_usuario

    # Populate expense_data from the template so the normal edit-field handlers work
    split_dict = _split_strategy_to_dict(template.split_strategy)
    payment_type_str = "credito" if template.payment_type == PaymentType.CREDIT else "debito"
    # Use start_year/start_month as a representative date for display
    import calendar as _calendar  # pylint: disable=import-outside-toplevel

    last_day = _calendar.monthrange(template.start_year, template.start_month)[1]
    representative_date = date(template.start_year, template.start_month, last_day).isoformat()

    estado_actual_usuario["expense_data"].update(
        {
            "service": "cargar gasto",
            "description": template.description,
            "amount": template.amount,
            "date": representative_date,
            "category": template.category,
            "payer_id": template.payer_id,
            "payment_type": payment_type_str,
            "installments": 1,
            "split_strategy": split_dict,
            "is_recurring": True,
            "is_recurring_edit": True,
        }
    )
    estado_actual_usuario["estado"] = "esperando_campo_a_editar"
    return [
        _field_edit_menu(number, estado_actual_usuario.get("expense_data"), is_multi_group=len(groups or []) > 1)
    ], estado_actual_usuario


def handle_waiting_for_recurring_delete_confirmation(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    number: str,
    estado_actual_usuario: Dict[str, Any],
    text: str,
    interactive_id: Optional[str],
    recurring_repo: "RecurringGroupExpenseRepository",
    member_service: MemberService,
    groups: Optional[List[Any]] = None,
) -> Tuple[List[str], Dict[str, Any]]:
    """User confirmed or cancelled the deletion of a recurring template."""
    confirmed = interactive_id == "sed_recur_del_btn_1" or "eliminar" in text.lower()

    if confirmed:
        template_id = estado_actual_usuario["expense_data"].get("selected_recurring_id")
        if template_id is not None:
            try:
                today = date.today()
                recurring_repo.deactivate(template_id)
                recurring_repo.delete_instances_from_month_onwards(template_id, today.year, today.month)
            except Exception as exc:  # pylint: disable=broad-except
                print(f"Failed to deactivate recurring template {template_id}: {exc}")
        estado_actual_usuario = clean_estado_usuario(estado_actual_usuario)
        options = ["🏠 Ir al Inicio", "👋 No gracias"]
        msg = button_reply_message(
            number,
            options,
            "✅ Gasto recurrente eliminado correctamente.",
            "⚙️ Admin Gastos Compartidos ⚙️",
            "sed1",
        )
        return [msg], estado_actual_usuario

    # Cancelled
    responses, estado_actual_usuario = handle_cancel(number, estado_actual_usuario, member_service, groups or [])
    return responses, estado_actual_usuario


# pylint: disable=too-many-branches, too-many-statements
# flake8: noqa: C901
# pylint: disable=too-many-arguments
# pylint: disable=too-many-positional-arguments
# pylint: disable=too-many-locals
def administrar_chatbot(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    text: str,
    number: str,
    message_id: str,
    estado_actual_usuario: Dict[str, Any],
    service: Optional[ExpenseService],
    member_service: MemberService,
    wpp_client: "WhatsAppClient",
    interactive_id: Optional[str] = None,
    groups: Optional[List[Any]] = None,
    recurring_repo: Optional["RecurringGroupExpenseRepository"] = None,
    income_repo: Optional["IncomeRepository"] = None,
    recurring_personal_repo: Optional["RecurringPersonalExpenseRepository"] = None,
    push_service: Optional[Any] = None,
) -> Dict[str, Any]:  # noqa: C901
    """logica del bot"""
    # pylint: disable=too-many-locals
    groups = groups or []
    is_personal = service is not None and service.is_personal_group()
    user_responses = []
    print("mensaje del usuario: ", text)
    print("estado actual del usuario: ", estado_actual_usuario["estado"])

    mark_read = mark_read_message(message_id)
    user_responses.append(mark_read)
    time.sleep(1)

    if "cancelar" in text.lower():
        update_member_last_chat(number, member_service)
        responses, estado_actual_usuario = handle_cancel(number, estado_actual_usuario, member_service, groups)
        user_responses.extend(responses)

    elif "cambiar grupo" in text.lower():
        update_member_last_chat(number, member_service)
        responses, estado_actual_usuario = handle_cambiar_grupo(number, estado_actual_usuario, groups)
        user_responses.extend(responses)

    elif "hola" in text.lower() or "inicio" in text.lower() or "entendido" in text.lower():
        update_member_last_chat(number, member_service)
        responses, estado_actual_usuario = handle_greetings(number, estado_actual_usuario, member_service, groups)
        user_responses.extend(responses)

    elif "no gracias" in text.lower():
        # Update last WhatsApp chat datetime at the start of any interaction
        update_member_last_chat(number, member_service)
        responses, estado_actual_usuario = handle_no_thanks(number, estado_actual_usuario, message_id)
        user_responses.extend(responses)

    elif "obtener documento" in text.lower():
        responses, estado_actual_usuario = handle_document_request(number, estado_actual_usuario, service, wpp_client)
        user_responses.extend(responses)

    elif "generar balance" in text.lower():
        responses, estado_actual_usuario = handle_balance_request(number, estado_actual_usuario, message_id)
        user_responses.extend(responses)

    elif "saldar cuentas" in text.lower():
        responses, estado_actual_usuario = send_acknowledgement_settle_accounts(number, estado_actual_usuario)
        user_responses.extend(responses)

    elif estado_actual_usuario["estado"] == "esperando_confirmacion_saldar_cuentas":
        responses, estado_actual_usuario = handle_settle_accounts(
            number,
            estado_actual_usuario,
            message_id,
            service,
            text,
            member_service=member_service,
            push_service=push_service,
        )
        user_responses.extend(responses)

    elif estado_actual_usuario["estado"] == "esperando_fecha_balance":
        responses, estado_actual_usuario = handle_waiting_for_balance_date(number, estado_actual_usuario, text, service)
        user_responses.extend(responses)

    elif "prestar plata" in text.lower():
        responses, estado_actual_usuario = handle_lending_money(number, estado_actual_usuario, message_id)
        user_responses.extend(responses)

    elif "gastos recurrentes" in text.lower():
        update_member_last_chat(number, member_service)
        group_id = estado_actual_usuario.get("group_id")
        if recurring_repo is not None and group_id is not None:
            responses, estado_actual_usuario = handle_gastos_recurrentes(
                number, estado_actual_usuario, recurring_repo, int(group_id)
            )
        else:
            responses = [text_message(number, "No se pudo acceder a los gastos recurrentes. Intentá de nuevo.")]
            estado_actual_usuario["estado"] = "inicial"
        user_responses.extend(responses)

    elif "gasto recurrente" in text.lower():
        if is_personal:
            responses, estado_actual_usuario = handle_personal_recurring_expense(
                number, estado_actual_usuario, message_id
            )
        else:
            responses, estado_actual_usuario = handle_recurring_expense(number, estado_actual_usuario, message_id)
        user_responses.extend(responses)

    elif "cargar ingreso" in text.lower():
        if is_personal:
            responses, estado_actual_usuario = handle_income_menu(number, estado_actual_usuario, message_id)
        else:
            responses = [text_message(number, "Esta función solo está disponible en grupos personales.")]
            estado_actual_usuario["estado"] = "inicial"
        user_responses.extend(responses)

    elif "cargar gasto" in text.lower():
        responses, estado_actual_usuario = handle_loading_expense(number, estado_actual_usuario, message_id)
        user_responses.extend(responses)

    elif estado_actual_usuario["estado"] == "esperando_monto":
        responses, estado_actual_usuario = handle_waiting_for_amount(number, estado_actual_usuario, message_id, text)
        user_responses.extend(responses)

    elif estado_actual_usuario["estado"] == "esperando_descripcion":
        _current_member = member_service.get_member_by_phone(number)
        responses, estado_actual_usuario = handle_waiting_for_description(
            number,
            estado_actual_usuario,
            text,
            service,
            is_personal=is_personal,
            current_member_id=_current_member.id if _current_member else None,
        )
        user_responses.extend(responses)

    elif estado_actual_usuario["estado"] == "esperando_pagador":
        responses, estado_actual_usuario = handle_waiting_for_payer(
            number, estado_actual_usuario, message_id, text, member_service
        )
        user_responses.extend(responses)

    elif estado_actual_usuario["estado"] == "esperando_fecha_pago":
        responses, estado_actual_usuario = handle_waiting_for_payment_date(
            number, estado_actual_usuario, text, member_service, message_id
        )
        user_responses.extend(responses)

    elif estado_actual_usuario["estado"] == "esperando_destinatario_prestamo":
        responses, estado_actual_usuario = handle_waiting_for_loan_recipient(
            number, estado_actual_usuario, text, member_service
        )
        user_responses.extend(responses)

    elif estado_actual_usuario["estado"] == "esperando_categoria":
        responses, estado_actual_usuario = handle_waiting_for_category(
            number, estado_actual_usuario, text, message_id, interactive_id
        )
        user_responses.extend(responses)

    elif estado_actual_usuario["estado"] == "esperando_tipo_pago":
        responses, estado_actual_usuario = handle_waiting_for_payment_type(
            number,
            estado_actual_usuario,
            message_id,
            text,
            service=service,
            member_service=member_service,
        )
        user_responses.extend(responses)

    elif estado_actual_usuario["estado"] == "esperando_cuotas":
        responses, estado_actual_usuario = handle_waiting_for_installments(
            number,
            estado_actual_usuario,
            text,
            service=service,
            member_service=member_service,
        )
        user_responses.extend(responses)

    elif estado_actual_usuario["estado"] == "esperando_estrategia":
        responses, estado_actual_usuario = handle_waiting_for_split_strategy(
            number, estado_actual_usuario, message_id, text, member_service, interactive_id, service
        )
        user_responses.extend(responses)

    elif estado_actual_usuario["estado"] == "esperando_definicion_participantes":
        responses, estado_actual_usuario = handle_waiting_for_participants_definition(
            number, estado_actual_usuario, text, member_service, interactive_id, service
        )
        user_responses.extend(responses)

    elif estado_actual_usuario["estado"] == "esperando_excluidos":
        responses, estado_actual_usuario = handle_waiting_for_excluded_members(
            number, estado_actual_usuario, member_service, interactive_id, service
        )
        user_responses.extend(responses)

    elif estado_actual_usuario["estado"] == "esperando_monto_para_miembro":
        responses, estado_actual_usuario = handle_waiting_for_amount_for_member(
            number, estado_actual_usuario, text, message_id, member_service, service
        )
        user_responses.extend(responses)

    elif estado_actual_usuario["estado"] == "esperando_porcentaje":
        responses, estado_actual_usuario = handle_waiting_for_percentage(
            number, estado_actual_usuario, text, member_service, service
        )
        user_responses.extend(responses)

    elif estado_actual_usuario["estado"] == "esperando_porcentaje_para_miembro":
        responses, estado_actual_usuario = handle_waiting_for_percentage_for_member(
            number, estado_actual_usuario, text, message_id, member_service, service
        )
        user_responses.extend(responses)

    elif estado_actual_usuario["estado"] == "esperando_campo_a_editar":
        responses, estado_actual_usuario = handle_waiting_for_field_selection(
            number, estado_actual_usuario, interactive_id, member_service, groups
        )
        user_responses.extend(responses)

    elif estado_actual_usuario["estado"] == "esperando_grupo_edicion":
        responses, estado_actual_usuario = handle_waiting_for_group_edit(
            number, estado_actual_usuario, interactive_id, groups, service, member_service
        )
        user_responses.extend(responses)

    elif estado_actual_usuario["estado"] == "esperando_nuevo_valor_campo":
        responses, estado_actual_usuario = handle_waiting_for_new_value(
            number, estado_actual_usuario, text, service, member_service
        )
        user_responses.extend(responses)

    elif estado_actual_usuario["estado"] == "esperando_nueva_categoria_edicion":
        responses, estado_actual_usuario = handle_waiting_for_new_category(
            number, estado_actual_usuario, interactive_id, service, member_service
        )
        user_responses.extend(responses)

    elif estado_actual_usuario["estado"] == "esperando_nuevo_pagador_edicion":
        responses, estado_actual_usuario = handle_waiting_for_new_payer(
            number, estado_actual_usuario, text, interactive_id, service, member_service
        )
        user_responses.extend(responses)

    elif estado_actual_usuario["estado"] == "esperando_nuevo_tipo_pago_edicion":
        responses, estado_actual_usuario = handle_waiting_for_new_payment_type(
            number, estado_actual_usuario, text, interactive_id, service, member_service
        )
        user_responses.extend(responses)

    elif estado_actual_usuario["estado"] == "esperando_nueva_recurrencia_edicion":
        responses, estado_actual_usuario = handle_waiting_for_new_recurrencia_edicion(
            number, estado_actual_usuario, text, interactive_id, service, member_service
        )
        user_responses.extend(responses)

    elif estado_actual_usuario["estado"] == "esperando_recurrencia":
        responses, estado_actual_usuario = handle_waiting_for_recurrencia(
            number, estado_actual_usuario, text, interactive_id, service, member_service
        )
        user_responses.extend(responses)

    elif estado_actual_usuario["estado"] == "esperando_seleccion_recurrente":
        responses, estado_actual_usuario = handle_waiting_for_recurring_selection(
            number, estado_actual_usuario, interactive_id
        )
        user_responses.extend(responses)

    elif estado_actual_usuario["estado"] == "esperando_accion_recurrente":
        if recurring_repo is None:
            user_responses.append(text_message(number, "This feature requires a database connection."))
        else:
            responses, estado_actual_usuario = handle_waiting_for_recurring_action(
                number, estado_actual_usuario, text, interactive_id, recurring_repo, member_service, groups
            )
            user_responses.extend(responses)

    elif estado_actual_usuario["estado"] == "esperando_confirmacion_eliminar_recurrente":
        if recurring_repo is None:
            user_responses.append(text_message(number, "This feature requires a database connection."))
        else:
            responses, estado_actual_usuario = handle_waiting_for_recurring_delete_confirmation(
                number, estado_actual_usuario, text, interactive_id, recurring_repo, member_service, groups
            )
            user_responses.extend(responses)

    elif estado_actual_usuario["estado"] == "esperando_confirmacion":
        update_member_last_chat(number, member_service)
        responses, estado_actual_usuario = handle_waiting_for_confirmation(
            number,
            estado_actual_usuario,
            text,
            service,
            member_service,
            interactive_id,
            recurring_repo,
            groups,
            push_service=push_service,
        )
        user_responses.extend(responses)

    elif estado_actual_usuario["estado"] == "esperando_confirmacion_duplicado":
        update_member_last_chat(number, member_service)
        responses, estado_actual_usuario = handle_waiting_for_duplicate_confirmation(
            number, estado_actual_usuario, text, service, member_service, interactive_id
        )
        user_responses.extend(responses)

    elif estado_actual_usuario["estado"] == "esperando_respuesta_mes_saldado":
        update_member_last_chat(number, member_service)
        responses, estado_actual_usuario = handle_waiting_for_settled_response(
            number, estado_actual_usuario, text, service, member_service, interactive_id, push_service=push_service
        )
        user_responses.extend(responses)

    elif estado_actual_usuario["estado"] == "esperando_fecha_gasto_saldado":
        update_member_last_chat(number, member_service)
        responses, estado_actual_usuario = handle_waiting_for_settled_date(
            number, estado_actual_usuario, text, service, member_service
        )
        user_responses.extend(responses)

    elif estado_actual_usuario["estado"] == "esperando_mes_inicio_recurrente_personal":
        responses, estado_actual_usuario = handle_waiting_for_personal_recurring_start_month(
            number, estado_actual_usuario, text, message_id, service, member_service
        )
        user_responses.extend(responses)

    elif estado_actual_usuario["estado"] == "esperando_confirmacion_recurrente_personal":
        update_member_last_chat(number, member_service)
        if recurring_personal_repo is None:
            user_responses.append(text_message(number, "No se pudo acceder al repositorio. Intentá de nuevo."))
        else:
            responses, estado_actual_usuario = handle_personal_recurring_confirmation(
                number, estado_actual_usuario, text, interactive_id, service, member_service, recurring_personal_repo
            )
            user_responses.extend(responses)

    elif estado_actual_usuario["estado"] == "esperando_tipo_ingreso":
        responses, estado_actual_usuario = handle_waiting_for_income_type(
            number, estado_actual_usuario, interactive_id, message_id
        )
        user_responses.extend(responses)

    elif estado_actual_usuario["estado"] == "esperando_monto_ingreso":
        responses, estado_actual_usuario = handle_waiting_for_income_amount(
            number, estado_actual_usuario, message_id, text
        )
        user_responses.extend(responses)

    elif estado_actual_usuario["estado"] == "esperando_descripcion_ingreso":
        responses, estado_actual_usuario = handle_waiting_for_income_label(
            number, estado_actual_usuario, message_id, text
        )
        user_responses.extend(responses)

    elif estado_actual_usuario["estado"] == "esperando_mes_inicio_ingreso":
        responses, estado_actual_usuario = handle_waiting_for_income_start_month(
            number, estado_actual_usuario, message_id, text
        )
        user_responses.extend(responses)

    elif estado_actual_usuario["estado"] == "esperando_confirmacion_ingreso":
        update_member_last_chat(number, member_service)
        if income_repo is None:
            user_responses.append(text_message(number, "No se pudo acceder al repositorio. Intentá de nuevo."))
        else:
            responses, estado_actual_usuario = handle_income_confirmation(
                number, estado_actual_usuario, text, interactive_id, member_service, service, income_repo
            )
            user_responses.extend(responses)

    elif estado_actual_usuario["estado"] == "inicial":
        update_member_last_chat(number, member_service)
        responses, estado_actual_usuario = handle_quick_expense(
            number, estado_actual_usuario, text, service, member_service
        )
        user_responses.extend(responses)

    else:
        update_member_last_chat(number, member_service)
        data = text_message(number, "Lo siento, no entendí lo que dijiste.")
        user_responses.append(data)

    for item in user_responses:
        print("enviando...", item)
        wpp_client.send_message(item)

    return estado_actual_usuario  # noqa: C901


def create_expense(
    number: str,
    estado_actual_usuario: Dict[str, Any],
    service: ExpenseService,
    split_strategy_dict: Dict[str, Any],
    member_service: MemberService,
    recurring_repo: Optional["RecurringGroupExpenseRepository"] = None,
    push_service: Optional[Any] = None,
):
    """create expense"""
    # pylint: disable=too-many-locals
    payment_type = (
        PaymentType.CREDIT
        if estado_actual_usuario["expense_data"]["payment_type"] in ("credito", "crédito", "credit")
        else PaymentType.DEBIT
    )
    expense_data = ExpenseCreate(
        description=estado_actual_usuario["expense_data"]["description"],
        amount=estado_actual_usuario["expense_data"]["amount"],
        date=estado_actual_usuario["expense_data"]["date"],
        category=CategorySchema(name=estado_actual_usuario["expense_data"]["category"]),
        payer_id=estado_actual_usuario["expense_data"]["payer_id"],
        payment_type=payment_type,
        installments=estado_actual_usuario["expense_data"]["installments"],
        split_strategy=SplitStrategySchema(**split_strategy_dict),
        currency=estado_actual_usuario["expense_data"].get("currency", "ARS"),
    )
    expense = service.create_expense(expense_data)

    # If marked as recurring, also create a recurring template
    if estado_actual_usuario["expense_data"].get("is_recurring") and recurring_repo is not None:
        try:
            expense_date = date.fromisoformat(str(estado_actual_usuario["expense_data"]["date"]))
            group_id = service.group_id
            recurring_data = RecurringGroupExpenseCreate(
                description=estado_actual_usuario["expense_data"]["description"],
                amount=estado_actual_usuario["expense_data"]["amount"],
                category=estado_actual_usuario["expense_data"]["category"],
                payer_id=estado_actual_usuario["expense_data"]["payer_id"],
                payment_type=payment_type,
                split_strategy=SplitStrategySchema(**split_strategy_dict),
                start_year=expense_date.year,
                start_month=expense_date.month,
            )
            recurring_repo.create(group_id, recurring_data)
        except Exception as exc:  # pylint: disable=broad-except
            print(f"Failed to create recurring template: {exc}")

    # Get all members to notify
    members = service.get_members()
    group_name = service.get_group_name()
    multi_group_ids = service.get_multi_group_member_ids(members)

    # Get creator member by phone number
    member_creator = member_service.get_member_by_phone(number)

    # Send notifications asynchronously
    if member_creator:
        print("the member creator is: ", member_creator.name)
        # pylint: disable=C0415  # Import outside toplevel
        from template.service_layer.notification_service import NotificationService

        notification_service = NotificationService()
        asyncio.run(
            notification_service.notify_expense_created(
                expense,
                members,
                member_creator,
                member_service,
                group_name=group_name,
                multi_group_member_ids=multi_group_ids,
                is_recurring=estado_actual_usuario["expense_data"].get("is_recurring", False),
                push_service=push_service,
            )
        )


# al parecer para Argentina, whatsapp agrega 549 como prefijo en lugar de 54,
# este codigo soluciona ese inconveniente.
def replace_start(s: str) -> str:
    """replace starting number"""
    number = s[3:]
    if s.startswith("521"):
        return "52" + number
    if s.startswith("549"):
        return "54" + number
    return s


def clean_estado_usuario(estado_actual_usuario: Dict[str, Any]) -> Dict[str, Any]:
    """clean user state"""
    estado_actual_usuario["estado"] = "inicial"
    estado_actual_usuario["expense_data"] = {
        "service": None,
        "description": None,
        "amount": None,
        "date": None,
        "category": None,
        "payer_id": None,
        "payment_type": None,
        "installments": 1,
        "split_strategy": None,
    }
    # Defensively clear any in-progress queue state
    for key in (
        "remaining_member_ids",
        "pending_percentages",
        "pending_amounts",
        "excluded_member_ids",
        "all_member_ids",
    ):
        estado_actual_usuario["expense_data"].pop(key, None)
    return estado_actual_usuario


def handle_greetings(  # pylint: disable=too-many-locals
    number: str,
    estado_actual_usuario: Dict[str, Any],
    member_service: MemberService,
    groups: Optional[List[Any]] = None,
) -> Tuple[List[str], Dict[str, Any]]:
    """handle greetings"""
    user_responses = []

    print(f"Validating number: {number}")
    member_name = member_service.get_member_name_by_phone(number)

    if not member_name:
        body = """👋 ¡Hola! Tu número no está registrado en Jirens Shared Expenses.
\n\nPara poder utilizar el servicio, por favor regístrate en:\nhttps://shared-expense-front.onrender.com/"""
        response = text_message(number, body)
        user_responses.append(response)
        return user_responses, estado_actual_usuario

    # Resolve active group name for the greeting line
    groups = groups or []
    active_group_id = estado_actual_usuario.get("group_id")
    active_group: Optional[Any] = None
    if active_group_id:
        active_group = next((g for g in groups if g.id == int(active_group_id)), None)
    if active_group is None and len(groups) == 1:
        active_group = groups[0]
    active_group_name = active_group.name if active_group else None

    _gt = active_group.group_type if active_group is not None else None
    is_personal_group = _gt is not None and (getattr(_gt, "value", _gt) == "personal")

    group_line = f"\n\n📋 Grupo activo: *{active_group_name}*" if active_group_name else ""
    body = (
        f"👋 ¡Hola {member_name}! Bienvenido a Jirens Shared Expenses ✨{group_line}\n"
        "¿Cómo podemos ayudarte hoy?\n\n"
        "⚡ Escribí directamente, ej: _gasté $500 en el super_\n"
        "📷 O enviá una foto del comprobante o ticket"
    )
    footer = "💡 Escribí cancelar para volver al inicio"
    if is_personal_group:
        options = ["💸 Cargar Gasto", "🔁 Gasto Recurrente", "💰 Cargar Ingreso"]
    else:
        options = ["💰 Cargar Gasto", "🔁 Gasto Recurrente", "💸 Prestar Plata", "📊 Generar Balance"]
    if len(groups) > 1:
        options.append("🔄 Cambiar Grupo")

    # member_select_message auto-picks button (≤3) or list (>3)
    user_responses.append(member_select_message(number, options, body, footer, "sed1"))

    # Detect groups the user joined since their last greeting
    known_ids: set = set(estado_actual_usuario.get("known_group_ids", []))
    current_ids = {g.id for g in groups}
    new_groups = [g for g in groups if g.id not in known_ids and known_ids]
    if new_groups:
        new_names = ", ".join(f"*{g.name}*" for g in new_groups)
        user_responses.append(
            text_message(number, f"💡 Te uniste a un nuevo grupo: {new_names}. Decí _cambiar grupo_ para cambiarte.")
        )

    estado_actual_usuario = clean_estado_usuario(estado_actual_usuario)
    estado_actual_usuario["known_group_ids"] = list(current_ids)

    return user_responses, estado_actual_usuario


def handle_cambiar_grupo(
    number: str,
    estado_actual_usuario: Dict[str, Any],
    groups: List[Any],
) -> Tuple[List[str], Dict[str, Any]]:
    """Clear the active group and prompt the user to pick a new one."""
    estado_actual_usuario.pop("group_id", None)
    estado_actual_usuario["estado"] = "esperando_seleccion_grupo"
    return [group_selector_message(number, groups)], estado_actual_usuario


def handle_document_request(  # pylint: disable=too-many-locals
    number: str, estado_actual_usuario: Dict[str, Any], service: ExpenseService, wpp_client: "WhatsAppClient"
) -> Tuple[List[str], Dict[str, Any]]:
    """handle document"""
    user_responses = []

    fecha = estado_actual_usuario["expense_data"]["date"]
    month_year = datetime.strptime(fecha, "%m-%Y")
    print("calculando balance para el mes y año: ", month_year.month, month_year.year)

    monthly_share = service.get_monthly_balance(month_year.year, month_year.month)
    monthly_balance_dict = monthly_share.balances if monthly_share else {}  # Dict[str, float]
    is_settled = bool(monthly_share and monthly_share.is_settled)
    print("monthly_balance_dict: ", monthly_balance_dict)
    monthly_expenses_list = service.get_monthly_expenses(month_year.year, month_year.month)

    print("instanciando el generador de PDF...")
    filename = f"balance_{month_year.month}_{month_year.year}.pdf"

    # Generar el PDF, utilizando como ruta de almacenamiento la variable de entorno STORAGE_PATH
    pdf_generator = ExpensePDF(storage_path=os.getenv("STORAGE_PATH", "/tmp/storage"))

    member_names_dict = service.get_member_names()  # Obtener nombres de miembros
    file_path = pdf_generator.generate_expense_report(
        monthly_expenses_list, monthly_balance_dict, filename, member_names_dict, is_settled=is_settled
    )
    print(f"Archivo PDF generado en: {file_path}")

    media_id = wpp_client.upload_media(file_path)[0]

    member_names = ", ".join(member_names_dict.values()) or "todos los miembros"
    caption = f"📑 Balance de {member_names} para {month_year.month}/{month_year.year}"

    document_data = document_message(number, media_id, caption, filename)
    user_responses.append(document_data)
    print("enviando documento...")

    options = ["💰 Cargar Gasto", "💸 Prestar Plata", "📊 Generar Balance"]
    footer = "⚙️ Admin Gastos Compartidos ⚙️"
    follow_up = member_select_message(number, options, "¿Querés hacer algo más?", footer, "sed1")
    user_responses.append(follow_up)
    estado_actual_usuario = clean_estado_usuario(estado_actual_usuario)

    return user_responses, estado_actual_usuario


def handle_balance_request(
    number: str, estado_actual_usuario: Dict[str, Any], message_id: str
) -> Tuple[List[str], Dict[str, Any]]:
    """handle balance"""
    user_responses = []

    estado_actual_usuario["expense_data"]["service"] = "generar balance"

    body = """📊 ¿De qué mes quieres ver el balance?\n
Por favor, ingresa el mes y año en el formato:\nMM-AAAA\n
✨ Ejemplo: 01-2025"""
    reply_text = reply_text_message(number, message_id, body)
    user_responses.append(reply_text)

    estado_actual_usuario["estado"] = "esperando_fecha_balance"

    return user_responses, estado_actual_usuario


def send_acknowledgement_settle_accounts(
    number: str, estado_actual_usuario: Dict[str, Any]
) -> Tuple[List[str], Dict[str, Any]]:
    """send acknowledge settle accounts"""
    user_responses = []

    fecha = estado_actual_usuario["expense_data"]["date"]

    body = f"⚠️ Estás a punto de saldar las cuentas para el mes y año: {fecha}.\n¿Estás seguro?"
    footer = "💡 Podés reabrir el mes cuando quieras"
    options = ["✅ Sí", "❌ No"]

    reply_button_data = button_reply_message(number, options, body, footer, "sed1")
    user_responses.append(reply_button_data)

    estado_actual_usuario["estado"] = "esperando_confirmacion_saldar_cuentas"

    return user_responses, estado_actual_usuario


def handle_settle_accounts(
    number: str,
    estado_actual_usuario: Dict[str, Any],
    message_id: str,
    service: ExpenseService,
    text: str,
    member_service: Optional[MemberService] = None,
    push_service: Optional[Any] = None,
) -> Tuple[List[str], Dict[str, Any]]:
    """handle settle shares"""
    user_responses = []

    if text.lower() == "no":
        body = "👍 ¡De acuerdo! ¿Podemos ayudarte con algo más?"
        options = ["🏠 Ir al Inicio", "👋 No gracias"]
        footer = "⚙️ Admin Gastos Compartidos ⚙️"

        reply_button_data = button_reply_message(number, options, body, footer, "sed1")
        user_responses.append(reply_button_data)

        return user_responses, estado_actual_usuario

    fecha = estado_actual_usuario["expense_data"]["date"]
    month_year = datetime.strptime(fecha, "%m-%Y")
    print("saldando cuentas para el mes y año: ", str(month_year.month), str(month_year.year))

    try:
        monthly_share_settled = service.settle_monthly_share(month_year.year, month_year.month)
        print(f"monthly_share_settled with balance: {monthly_share_settled.balances}")

        if member_service and not service.is_personal_group():
            # pylint: disable=C0415  # Import outside toplevel
            from template.service_layer.notification_service import NotificationService

            settler = member_service.get_member_by_phone(number)
            members = service.get_members()
            group_name = service.get_group_name() or ""
            asyncio.run(
                NotificationService().notify_settlement(
                    year=month_year.year,
                    month=month_year.month,
                    actor_member_id=settler.id if settler else -1,
                    members=members,
                    member_service=member_service,
                    group_name=group_name,
                    group_id=service.group_id,
                    push_service=push_service,
                )
            )

        body = "✨ ¡Cuentas saldadas!\n\n¿Te gustaría hacer algo más? 🤔"
        options = ["🏠 Ir al Inicio", "👋 No gracias", "📄 Obtener Documento"]
        footer = "⚙️ Admin Gastos Compartidos ⚙️"

        reply_button_data = button_reply_message(number, options, body, footer, "sed1")
        user_responses.append(reply_button_data)

    except ValueError as e:
        print("Error al saldar cuentas: ", e)
        reply_text = reply_text_message(number, message_id, str(e))
        user_responses.append(reply_text)

    return user_responses, estado_actual_usuario


def handle_waiting_for_balance_date(
    number: str, estado_actual_usuario: Dict[str, Any], text: str, service: ExpenseService
) -> Tuple[List[str], Dict[str, Any]]:
    """handle waiting for payment date"""
    user_responses = []

    def process_balance(month_year: datetime) -> MonthlyShare:
        monthly_balance = service.get_monthly_balance(month_year.year, month_year.month)
        if isinstance(monthly_balance, MonthlyShare):
            return monthly_balance
        return None

    def generate_balance_message(monthly_balance: MonthlyShare, month_year: datetime) -> str:
        balances_message = f"Balances de gastos para {month_year.month}/{month_year.year}:\n\n"
        member_names_dict = service.get_member_names()  # Obtener nombres de miembros
        for member_id, balance in monthly_balance.balances.items():
            member_name = member_names_dict.get(int(member_id), "Desconocido")
            if balance > 0:
                balances_message += f"🤑 {member_name} debe recibir ${balance}\n"
            elif balance < 0:
                balances_message += f"🥵 {member_name} debe pagar ${-balance}\n"
            else:
                balances_message += f"🙂 {member_name} estas al dia\n"
        transfers = compute_debt_transfers(monthly_balance.balances)
        if transfers:
            balances_message += "\n💸 Quién le paga a quién:\n"
            for debtor_id, creditor_id, amount in transfers:
                debtor = member_names_dict.get(debtor_id, "?")
                creditor = member_names_dict.get(creditor_id, "?")
                balances_message += f"  {debtor} → {creditor}: ${format_amount_es(amount)}\n"
        return balances_message

    try:
        month_year = datetime.strptime(text.lower(), "%m-%Y")
        estado_actual_usuario["expense_data"]["date"] = text.lower()

        print("calculando balance para el mes y año: ", month_year.month, month_year.year)

        monthly_balance = process_balance(month_year)
        if monthly_balance:
            body = generate_balance_message(monthly_balance, month_year)
            options = ["📄 Obtener Documento", "💰 Saldar Cuentas", "🏠 Ir al Inicio"]
            reply_button_data = button_reply_message(number, options, body, "⚙️ Admin Gastos Compartidos ⚙️", "sed1")
            user_responses.append(reply_button_data)
        else:
            user_responses.append(text_message(number, "No se encontraron gastos para el mes y año seleccionados."))

        return user_responses, estado_actual_usuario

    except ValueError:
        user_responses.append(
            text_message(number, "El formato ingresado no es válido. Por favor, intenta de nuevo con\nMM-AAAA.")
        )
        return user_responses, estado_actual_usuario


def handle_lending_money(
    number: str, estado_actual_usuario: Dict[str, Any], message_id: str
) -> Tuple[List[str], Dict[str, Any]]:
    """handle lend money"""
    user_responses = []

    estado_actual_usuario["expense_data"]["service"] = "prestar plata"

    body = """💸 ¿Cuánto dinero deseas prestar?\n\nPor favor, ingresa el monto sin símbolos\n
✨ Ejemplo: 1234,56"""
    reply_text = reply_text_message(number, message_id, body)
    user_responses.append(reply_text)

    estado_actual_usuario["estado"] = "esperando_monto"

    return user_responses, estado_actual_usuario


def handle_loading_expense(
    number: str, estado_actual_usuario: Dict[str, Any], message_id: str
) -> Tuple[List[str], Dict[str, Any]]:
    """handle loading expense"""
    user_responses = []

    estado_actual_usuario["expense_data"]["service"] = "cargar gasto"

    body = """💰 ¿Cuál es el monto del gasto?\n\nPor favor, ingresa el valor sin símbolos\n
✨ Ejemplo: 1234,56"""
    reply_text = reply_text_message(number, message_id, body)
    user_responses.append(reply_text)

    estado_actual_usuario["estado"] = "esperando_monto"

    return user_responses, estado_actual_usuario


def handle_recurring_expense(
    number: str, estado_actual_usuario: Dict[str, Any], message_id: str
) -> Tuple[List[str], Dict[str, Any]]:
    """Start the recurring-expense flow (always debit/1 installment — like loading an expense but recurring)."""
    estado_actual_usuario["expense_data"]["service"] = "gasto recurrente"
    estado_actual_usuario["expense_data"]["is_recurring"] = True

    body = """🔁 *Gasto Recurrente* — ¿Cuál es el monto?\n\nPor favor, ingresa el valor sin símbolos\n
✨ Ejemplo: 1234,56"""
    reply_text = reply_text_message(number, message_id, body)
    estado_actual_usuario["estado"] = "esperando_monto"
    return [reply_text], estado_actual_usuario


def _parse_amount_with_currency(text: str) -> tuple:
    """Parse amount text, detecting USD indicators. Returns (amount, currency)."""
    raw = text.strip()
    currency = "ARS"
    # Detect USD indicators (prefix or suffix, case-insensitive)
    usd_patterns = ["USD", "U$S", "US$", "u$s", "usd"]
    for pat in usd_patterns:
        if raw.upper().startswith(pat.upper()):
            raw = raw[len(pat) :].strip()
            currency = "USD"
            break
        if raw.upper().endswith(pat.upper()):
            raw = raw[: -len(pat)].strip()
            currency = "USD"
            break
    # Normalize and parse
    amount = float(raw.replace(",", "."))
    return amount, currency


def handle_waiting_for_amount(
    number: str, estado_actual_usuario: Dict[str, Any], message_id: str, text: str
) -> Tuple[List[str], Dict[str, Any]]:
    """handle waiting for amount"""
    user_responses = []
    print("esperando_monto")
    try:
        amount, currency = _parse_amount_with_currency(text)
        estado_actual_usuario["expense_data"]["amount"] = amount
        estado_actual_usuario["expense_data"]["currency"] = currency

        body = "🖊️ ¿Cuál es el motivo del gasto?\n\nPor favor, escribe una breve descripción 📝"
        reply_text = reply_text_message(number, message_id, body)
        user_responses.append(reply_text)

        estado_actual_usuario["estado"] = "esperando_descripcion"

    except ValueError:
        error_message = text_message(
            number,
            "❌ El monto ingresado no es válido. Por favor, intenta de nuevo.\n"
            "(podés usar punto o coma para los decimales, ej: 1234,56)",
        )
        user_responses.append(error_message)

    return user_responses, estado_actual_usuario


def handle_waiting_for_description(
    number: str,
    estado_actual_usuario: Dict[str, Any],
    text: str,
    expense_service: ExpenseService,
    is_personal: bool = False,
    current_member_id: Optional[int] = None,
) -> Tuple[List[str], Dict[str, Any]]:
    """handle waiting for desc"""
    user_responses = []
    estado_actual_usuario["expense_data"]["description"] = text.lower()

    if is_personal:
        # Personal group: auto-set payer and split, skip payer selection
        estado_actual_usuario["expense_data"]["payer_id"] = current_member_id
        estado_actual_usuario["expense_data"]["split_strategy"] = {"type": "equal"}
        estado_actual_usuario["expense_data"]["is_personal"] = True
        service_type = estado_actual_usuario["expense_data"].get("service")
        if service_type == "gasto recurrente personal":
            # Recurring personal: go directly to category (no date)
            user_responses.append(category_select_message(number))
            estado_actual_usuario["estado"] = "esperando_categoria"
        else:
            # Regular personal expense: ask for date
            body = (
                "📅 ¿Cuándo se realizó el gasto?\n\n"
                "_o escribí la fecha:_\n"
                "_DD/MM/AAAA, DD-MM-AAAA, DD-MM o DD/MM (año actual)_"
            )
            footer = "⚙️ Admin Gastos Compartidos ⚙️"
            options = ["Hoy", "Ayer"]
            reply_button_data = button_reply_message(number, options, body, footer, "sed_fecha")
            user_responses.append(reply_button_data)
            estado_actual_usuario["estado"] = "esperando_fecha_pago"
        return user_responses, estado_actual_usuario

    if estado_actual_usuario["expense_data"]["service"] in ("cargar gasto", "gasto recurrente"):
        body = "👤 ¿Quién realizó el gasto?\n\nSelecciona la persona que pagó ⬇️"
    else:
        body = "👤 ¿Quién realizó el préstamo?\n\nSelecciona la persona que prestó el dinero ⬇️"

    footer = "⚙️ Admin Gastos Compartidos ⚙️"
    members_dict = expense_service.get_member_names()
    options = list(members_dict.values())

    estado_actual_usuario["estado"] = "esperando_pagador"
    reply_button_data = member_select_message(number, options, body, footer, "sed1")
    user_responses.append(reply_button_data)

    return user_responses, estado_actual_usuario


def handle_waiting_for_payer(
    number: str, estado_actual_usuario: Dict[str, Any], message_id: str, text: str, member_service: MemberService
) -> Tuple[List[str], Dict[str, Any]]:
    """handle waiting for payer"""
    user_responses = []

    payer_id = member_service.get_member_id_by_name(text.lower())

    if payer_id is None:
        error_message = text_message(
            number, "❌ No se encontró a la persona seleccionada. Por favor, intenta de nuevo."
        )
        user_responses.append(error_message)
        return user_responses, estado_actual_usuario

    estado_actual_usuario["expense_data"]["payer_id"] = payer_id

    body = (
        "📅 ¿Cuándo se realizó el gasto?\n\n"
        "_o escribí la fecha:_\n"
        "_DD/MM/AAAA, DD-MM-AAAA, DD-MM o DD/MM (año actual)_"
    )
    footer = "⚙️ Admin Gastos Compartidos ⚙️"
    options = ["Hoy", "Ayer"]
    reply_button_data = button_reply_message(number, options, body, footer, "sed_fecha")
    user_responses.append(reply_button_data)

    estado_actual_usuario["estado"] = "esperando_fecha_pago"

    return user_responses, estado_actual_usuario


def handle_waiting_for_payment_date(  # pylint: disable=too-many-locals
    number: str, estado_actual_usuario: Dict[str, Any], text: str, member_service: MemberService, message_id: str
) -> Tuple[List[str], Dict[str, Any]]:
    """handle waiting for payment date"""
    user_responses = []
    try:
        estado_actual_usuario["expense_data"]["date"] = parse_user_date(text).isoformat()

        # SI ES UN PRESTAMO, LUEGO DE LA FECHA YA PODEMOS CARGARLO ##
        if estado_actual_usuario["expense_data"]["service"] == "prestar plata":
            print("cargando el prestamo...")
            payer_id = estado_actual_usuario["expense_data"]["payer_id"]
            all_members = member_service.list_members()
            non_payer_ids = [m.id for m in all_members if m.id != payer_id]

            if len(non_payer_ids) == 1:
                # 2-member fast-path: auto-assign the only non-payer as recipient
                id_of_not_payer = non_payer_ids[0]
                split_strategy_dict = {
                    "type": "percentage",
                    "percentages": {payer_id: 0, id_of_not_payer: 100},
                }
                estado_actual_usuario["expense_data"]["payment_type"] = "debito"
                estado_actual_usuario["expense_data"]["category"] = "prestamo"
                estado_actual_usuario["expense_data"]["split_strategy"] = split_strategy_dict

                conf_responses, estado_actual_usuario = _make_confirmation_response(
                    number, estado_actual_usuario, None, member_service
                )
                user_responses.extend(conf_responses)
            else:
                # N-member path: ask who receives the loan
                non_payer_names = [member_service.get_member_name_by_id(mid) for mid in non_payer_ids]
                body = "👤 ¿A quién le estás prestando el dinero?\n\nSelecciona el destinatario ⬇️"
                footer = "⚙️ Admin Gastos Compartidos ⚙️"
                reply_data = member_select_message(number, non_payer_names, body, footer, "sed1")
                user_responses.append(reply_data)
                estado_actual_usuario["estado"] = "esperando_destinatario_prestamo"

        else:
            user_responses.append(category_select_message(number))
            estado_actual_usuario["estado"] = "esperando_categoria"

    except ValueError:
        user_responses.append(
            text_message(
                number,
                "❌ No pude entender la fecha. Podés escribir _hoy_, _ayer_, "
                "o una fecha como _15/03/2025_, _15-03-2025_ o _15-03_.",
            )
        )
        return user_responses, estado_actual_usuario
    return user_responses, estado_actual_usuario


def handle_waiting_for_loan_recipient(
    number: str, estado_actual_usuario: Dict[str, Any], text: str, member_service: MemberService
) -> Tuple[List[str], Dict[str, Any]]:
    """handle N-member loan: resolve recipient by name and build the split strategy."""
    user_responses = []
    payer_id = estado_actual_usuario["expense_data"]["payer_id"]
    recipient_id = member_service.get_member_id_by_name(text.lower())

    if recipient_id is None or recipient_id == payer_id:
        error_message = text_message(number, "❌ No se encontró al destinatario. Por favor, intenta de nuevo.")
        user_responses.append(error_message)
        return user_responses, estado_actual_usuario

    split_strategy_dict = {
        "type": "percentage",
        "percentages": {payer_id: 0, recipient_id: 100},
    }
    estado_actual_usuario["expense_data"]["payment_type"] = "debito"
    estado_actual_usuario["expense_data"]["category"] = "prestamo"
    estado_actual_usuario["expense_data"]["split_strategy"] = split_strategy_dict

    conf_responses, estado_actual_usuario = _make_confirmation_response(
        number, estado_actual_usuario, None, member_service
    )
    user_responses.extend(conf_responses)

    return user_responses, estado_actual_usuario


def handle_waiting_for_category(
    number: str,
    estado_actual_usuario: Dict[str, Any],
    text: str,
    message_id: str,
    interactive_id: Optional[str] = None,
) -> Tuple[List[str], Dict[str, Any]]:
    """handle waiting for category"""
    user_responses = []
    print("esperando_categoria")

    resolved_category: Optional[str] = None

    # Only accept interactive list reply with cat_<name> ID — no typed number/name fallback
    if interactive_id and interactive_id.startswith("cat_"):
        cat_name = interactive_id[len("cat_") :]
        if Category.is_valid_category(cat_name) and not Category.is_internal_category(cat_name):
            resolved_category = cat_name

    if resolved_category is None:
        error_prefix = text_message(number, "❌ Por favor, seleccioná una categoría de la lista.")
        user_responses.append(error_prefix)
        user_responses.append(category_select_message(number))
        return user_responses, estado_actual_usuario

    estado_actual_usuario["expense_data"]["category"] = resolved_category

    service_type = estado_actual_usuario["expense_data"].get("service")

    # Personal recurring expense: after category → ask for start month
    if service_type == "gasto recurrente personal":
        body = "📅 ¿Desde qué mes empieza este gasto?\n\nEscribí en formato MM/AAAA\n✨ Ejemplo: 06/2026"
        reply = reply_text_message(number, message_id, body)
        user_responses.append(reply)
        estado_actual_usuario["estado"] = "esperando_mes_inicio_recurrente_personal"
        return user_responses, estado_actual_usuario

    # Shared recurring expenses are always debit / 1 installment — skip tipo_pago and cuotas
    if service_type == "gasto recurrente":
        estado_actual_usuario["expense_data"]["payment_type"] = "debito"
        estado_actual_usuario["expense_data"]["installments"] = 1
        body = "📊 ¿Cómo deseas dividir el gasto?"
        footer = "⚙️ Admin Gastos Compartidos ⚙️"
        options = ["⚖️ Partes iguales", "📊 Por porcentajes", "💵 Montos exactos"]
        reply_button_data = button_reply_message(number, options, body, footer, "sed1")
        user_responses.append(reply_button_data)
        estado_actual_usuario["estado"] = "esperando_estrategia"
        return user_responses, estado_actual_usuario

    body = "💳 ¿Qué método de pago se utilizó?\n\nSelecciona una opción ⬇️"
    footer = "⚙️ Admin Gastos Compartidos ⚙️"
    options = ["💰 Débito", "💳 Crédito 1 cuota", "💳 Crédito en cuotas"]

    reply_button_data = button_reply_message(number, options, body, footer, "sed1")
    user_responses.append(reply_button_data)

    estado_actual_usuario["estado"] = "esperando_tipo_pago"

    return user_responses, estado_actual_usuario


def handle_waiting_for_payment_type(
    number: str,
    estado_actual_usuario: Dict[str, Any],
    message_id: str,
    text: str,
    service: Optional[ExpenseService] = None,
    member_service: Optional[MemberService] = None,
) -> Tuple[List[str], Dict[str, Any]]:
    """handle waiting for payment — 3 options: Débito / Crédito 1 cuota / Crédito en cuotas"""
    user_responses = []
    is_personal = estado_actual_usuario["expense_data"].get("is_personal", False)

    print("esperando_tipo_pago")

    text_lower = text.lower()
    if "1 cuota" in text_lower:
        # Crédito, single installment — skip cuotas question
        estado_actual_usuario["expense_data"]["payment_type"] = "credito"
        estado_actual_usuario["expense_data"]["installments"] = 1
        if is_personal and service and member_service:
            return _make_confirmation_response(number, estado_actual_usuario, service, member_service)
        body = "📊 ¿Cómo deseas dividir el gasto?"
        footer = "⚙️ Admin Gastos Compartidos ⚙️"
        options = ["⚖️ Partes iguales", "📊 Por porcentajes", "💵 Montos exactos"]
        reply_button_data = button_reply_message(number, options, body, footer, "sed1")
        user_responses.append(reply_button_data)
        estado_actual_usuario["estado"] = "esperando_estrategia"
    elif "cuotas" in text_lower or "crédito" in text_lower or "credito" in text_lower:
        # Crédito en cuotas — ask how many
        estado_actual_usuario["expense_data"]["payment_type"] = "credito"
        body = "🔢 ¿En cuántas cuotas?"
        reply_text = reply_text_message(number, message_id, body)
        user_responses.append(reply_text)
        estado_actual_usuario["estado"] = "esperando_cuotas"
    else:
        # Débito (default)
        estado_actual_usuario["expense_data"]["payment_type"] = "debito"
        if is_personal and service and member_service:
            return _make_confirmation_response(number, estado_actual_usuario, service, member_service)
        body = "📊 ¿Cómo deseas dividir el gasto?"
        footer = "⚙️ Admin Gastos Compartidos ⚙️"
        options = ["⚖️ Partes iguales", "📊 Por porcentajes", "💵 Montos exactos"]
        reply_button_data = button_reply_message(number, options, body, footer, "sed1")
        user_responses.append(reply_button_data)
        estado_actual_usuario["estado"] = "esperando_estrategia"

    return user_responses, estado_actual_usuario


def handle_waiting_for_installments(
    number: str,
    estado_actual_usuario: Dict[str, Any],
    text: str,
    service: Optional[ExpenseService] = None,
    member_service: Optional[MemberService] = None,
) -> Tuple[List[str], Dict[str, Any]]:
    """handle waiting for installments"""
    user_responses = []
    is_personal = estado_actual_usuario["expense_data"].get("is_personal", False)
    print("esperando_cuotas")
    try:
        cuotas = int(text)
        if cuotas < 2:
            raise ValueError("Número de cuotas inválido")
        estado_actual_usuario["expense_data"]["installments"] = cuotas

        # If we arrived here from the edit-payment-type flow, go straight to summary
        if estado_actual_usuario.get("editing_cuotas_from_edit"):
            estado_actual_usuario.pop("editing_cuotas_from_edit", None)
            return _apply_field_edit_and_confirm(number, estado_actual_usuario, service, member_service)

        if is_personal and service and member_service:
            return _make_confirmation_response(number, estado_actual_usuario, service, member_service)

        body = "📊 ¿Cómo deseas dividir el gasto?"
        footer = "⚙️ Admin Gastos Compartidos ⚙️"
        options = ["⚖️ Partes iguales", "📊 Por porcentajes", "💵 Montos exactos"]

        reply_button_data = button_reply_message(number, options, body, footer, "sed1")
        user_responses.append(reply_button_data)

        estado_actual_usuario["estado"] = "esperando_estrategia"

    except ValueError:
        error_message = text_message(number, "Ingresá un número entero de cuotas (2 o más).")
        user_responses.append(error_message)

    return user_responses, estado_actual_usuario


def parse_user_date(text: str) -> date:
    """Parse flexible date input: 'hoy', 'ayer', DD-MM, DD/MM, DD-MM-YYYY, DD/MM/YYYY.

    Raises ValueError if none of the patterns match.
    """
    normalized = text.strip().lower()
    today = datetime.now().date()
    if normalized == "hoy":
        return today
    if normalized == "ayer":
        from datetime import timedelta  # pylint: disable=C0415

        return today - timedelta(days=1)
    patterns = ["%d-%m-%Y", "%d/%m/%Y", "%d-%m", "%d/%m"]
    for fmt in patterns:
        try:
            parsed = datetime.strptime(normalized, fmt)
            if fmt in ("%d-%m", "%d/%m"):
                return parsed.replace(year=today.year).date()
            return parsed.date()
        except ValueError:
            continue
    raise ValueError(f"No se pudo interpretar la fecha: {text!r}")


def get_expense_summary(  # pylint: disable=too-many-locals
    expense_data: Dict[str, Any], member_service: MemberService, group_name: str = "", is_personal: bool = False
) -> str:
    """Generate a summary of the expense for confirmation."""
    is_loan = expense_data.get("service") == "prestar plata"
    is_recurring = expense_data.get("is_recurring", False)
    if is_loan:
        header = "📝 *Resumen del préstamo:*"
    elif is_recurring:
        header = "🔁 *Gasto Recurrente* (se repetirá todos los meses)"
    else:
        header = "📝 *Resumen del gasto:*"

    installments = expense_data.get("installments", 1) or 1
    payment_type_raw = expense_data.get("payment_type", "")
    payer_id = expense_data.get("payer_id")
    category_name = expense_data.get("category", "")

    currency_sym = "US$ " if expense_data.get("currency", "ARS") == "USD" else "$"
    summary = [
        header,
    ]
    if group_name:
        summary.append(f"🏠 Grupo: {group_name}")
    summary += [
        f"💬 Descripción: {expense_data.get('description', '')}",
        f"💰 Monto: {currency_sym}{format_amount_es(expense_data.get('amount', 0))}",
        f"📅 Fecha: {format_date_es(expense_data.get('date', ''))}",
        f"📂 Categoría: {format_category_es(category_name)}",
    ]
    if not is_personal:
        summary.append(f"👤 Pagador: {format_member_name_es(payer_id, member_service)}")
    if not is_recurring:
        summary.append(f"💳 Método de pago: {format_payment_type_es(payment_type_raw, installments)}")

    if not is_personal:
        split_strategy = expense_data.get("split_strategy", {})
        if split_strategy:
            strategy_type = split_strategy.get("type", "")
            if strategy_type == "equal" and split_strategy.get("participant_ids"):
                names = [format_member_name_es(int(mid), member_service) for mid in split_strategy["participant_ids"]]
                summary.append("💡 División: Partes iguales entre " + ", ".join(names))
            elif strategy_type == "equal":
                summary.append("💡 División: Partes iguales")
            elif strategy_type == "percentage":
                percentages = split_strategy.get("percentages", {})
                summary.append("\n💹 *Porcentajes de división:*")
                for member_id, percentage in percentages.items():
                    name = format_member_name_es(int(member_id), member_service)
                    summary.append(f"- {name}: {percentage}%")
            elif strategy_type == "exact":
                amounts = split_strategy.get("amounts", {})
                summary.append("\n💵 *Montos asignados:*")
                for member_id, amount_val in amounts.items():
                    name = format_member_name_es(int(member_id), member_service)
                    summary.append(f"- {name}: ${format_amount_es(amount_val)}")

    return "\n".join(summary)


def handle_waiting_for_split_strategy(  # pylint: disable=too-many-locals,too-many-branches
    number: str,
    estado_actual_usuario: Dict[str, Any],
    message_id: str,
    text: str,
    member_service: MemberService,
    interactive_id: Optional[str] = None,
    service: Optional[ExpenseService] = None,
) -> Tuple[List[str], Dict[str, Any]]:
    """handle waiting for split — 3 options: Partes iguales / Porcentajes / Montos exactos"""
    user_responses = []

    print("esperando_estrategia")

    text_lower = text.lower()
    is_percentage = interactive_id == "sed_split_btn_2" or "porcentaje" in text_lower
    is_exact = (
        interactive_id == "sed_split_btn_3"
        or "exacto" in text_lower
        or ("monto" in text_lower and "porcentaje" not in text_lower)
    )

    if is_percentage:
        payer_id = estado_actual_usuario["expense_data"]["payer_id"]
        all_members = member_service.list_members()
        non_payer_ids = [m.id for m in all_members if m.id != payer_id]

        if len(non_payer_ids) == 1:
            body = (
                "📊 ¿Qué porcentaje corresponde al pagador?\n\n"
                "Por favor, ingresa solo el número sin símbolos\n\n"
                "✨ Ejemplo: 65.4"
            )
            reply_text = reply_text_message(number, message_id, body)
            user_responses.append(reply_text)
            estado_actual_usuario["estado"] = "esperando_porcentaje"
        else:
            estado_actual_usuario["expense_data"]["remaining_member_ids"] = non_payer_ids
            estado_actual_usuario["expense_data"]["pending_percentages"] = {}
            first_name = member_service.get_member_name_by_id(non_payer_ids[0])
            body = (
                f"📊 ¿Qué porcentaje le corresponde a {first_name}?\n\n"
                "Por favor, ingresa solo el número sin símbolos\n\n"
                "✨ Ejemplo: 35.0"
            )
            reply_text = reply_text_message(number, message_id, body)
            user_responses.append(reply_text)
            estado_actual_usuario["estado"] = "esperando_porcentaje_para_miembro"

    elif is_exact:
        payer_id = estado_actual_usuario["expense_data"]["payer_id"]
        all_members = member_service.list_members()
        non_payer_ids = [m.id for m in all_members if m.id != payer_id]
        total = estado_actual_usuario["expense_data"]["amount"]

        estado_actual_usuario["expense_data"]["remaining_member_ids"] = non_payer_ids
        estado_actual_usuario["expense_data"]["pending_amounts"] = {}
        first_name = member_service.get_member_name_by_id(non_payer_ids[0])
        body = (
            f"💵 ¿Cuánto le corresponde a {first_name}?\n\n"
            f"Total del gasto: ${format_amount_es(total)}\n"
            f"Asignado hasta ahora: $0,00\n"
            f"Restante por asignar: ${format_amount_es(total)}\n\n"
            "_Podés escribir el monto con punto o coma (ej: 250 o 250,50)._"
        )
        user_responses.append(reply_text_message(number, message_id, body))
        estado_actual_usuario["estado"] = "esperando_monto_para_miembro"

    else:
        # Partes iguales
        all_members = member_service.list_members()
        if len(all_members) >= 3:
            body = "👥 ¿Quiénes participan en este gasto?"
            footer = "⚙️ Admin Gastos Compartidos ⚙️"
            options = ["👥 Todos participan", "✂️ Excluir a alguien"]
            reply_button_data = button_reply_message(number, options, body, footer, "sed_part")
            user_responses.append(reply_button_data)
            estado_actual_usuario["estado"] = "esperando_definicion_participantes"
        else:
            strategy_dict: Dict[str, Any] = {"type": "equal"}
            estado_actual_usuario["expense_data"]["split_strategy"] = strategy_dict
            conf_responses, estado_actual_usuario = _next_after_strategy(
                number, estado_actual_usuario, service, member_service
            )
            user_responses.extend(conf_responses)

    return user_responses, estado_actual_usuario


def handle_waiting_for_participants_definition(
    number: str,
    estado_actual_usuario: Dict[str, Any],
    text: str,
    member_service: MemberService,
    interactive_id: Optional[str] = None,
    service: Optional[ExpenseService] = None,
) -> Tuple[List[str], Dict[str, Any]]:
    """Two-button branch: 'Todos participan' vs 'Excluir a alguien'."""
    user_responses = []

    text_lower = text.lower()
    wants_exclude = interactive_id == "sed_part_btn_2" or "excluir" in text_lower or "alguien" in text_lower

    if wants_exclude:
        all_members = member_service.list_members()
        estado_actual_usuario["expense_data"]["excluded_member_ids"] = []
        estado_actual_usuario["expense_data"]["all_member_ids"] = [m.id for m in all_members]
        user_responses.append(_exclusion_list_message(number, all_members, []))
        estado_actual_usuario["estado"] = "esperando_excluidos"
    else:
        # Todos participan
        estado_actual_usuario["expense_data"]["split_strategy"] = {"type": "equal"}
        conf_responses, estado_actual_usuario = _next_after_strategy(
            number, estado_actual_usuario, service, member_service
        )
        user_responses.extend(conf_responses)

    return user_responses, estado_actual_usuario


def _exclusion_list_message(number: str, all_members: list, excluded_ids: List[int]) -> str:
    """Build a list_reply showing remaining members to exclude plus a 'Listo' sentinel."""
    rows = []
    for m in all_members:
        if m.id not in excluded_ids:
            rows.append({"id": f"exc_{m.id}", "title": m.name, "description": ""})
    rows.append({"id": "exc_done", "title": "✅ Listo", "description": "Terminar selección"})

    excluded_names = [m.name for m in all_members if m.id in excluded_ids]
    excluded_str = ", ".join(excluded_names) if excluded_names else "nadie aún"
    body = f"✂️ Tocá los miembros que NO participan.\nExcluidos: {excluded_str}"

    return json.dumps(
        {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": number,
            "type": "interactive",
            "interactive": {
                "type": "list",
                "body": {"text": body},
                "footer": {"text": "⚙️ Admin Gastos Compartidos ⚙️"},
                "action": {
                    "button": "Ver Miembros",
                    "sections": [{"title": "Miembros", "rows": rows}],
                },
            },
        }
    )


def handle_waiting_for_excluded_members(  # pylint: disable=too-many-locals
    number: str,
    estado_actual_usuario: Dict[str, Any],
    member_service: MemberService,
    interactive_id: Optional[str] = None,
    service: Optional[ExpenseService] = None,
) -> Tuple[List[str], Dict[str, Any]]:
    """Toggle-list: accumulate excluded members, finalise on 'Listo'."""
    user_responses = []
    all_members = member_service.list_members()
    excluded_ids: List[int] = estado_actual_usuario["expense_data"].get("excluded_member_ids", [])
    all_ids = [m.id for m in all_members]

    if interactive_id == "exc_done" or not interactive_id:
        # Finalise
        if not excluded_ids:
            participant_ids = None  # all members
        else:
            participant_ids = [mid for mid in all_ids if mid not in excluded_ids]
            if not participant_ids:
                # Everyone excluded — re-prompt
                user_responses.append(
                    _exclusion_list_message(
                        number,
                        all_members,
                        excluded_ids,
                    )
                )
                error = json.dumps(
                    {
                        "messaging_product": "whatsapp",
                        "recipient_type": "individual",
                        "to": number,
                        "type": "text",
                        "text": {"body": "❌ Debe participar al menos una persona. Seleccioná quién excluir."},
                    }
                )
                user_responses.insert(0, error)
                return user_responses, estado_actual_usuario

        strategy_dict: Dict[str, Any] = {"type": "equal"}
        if participant_ids is not None:
            strategy_dict["participant_ids"] = participant_ids

        estado_actual_usuario["expense_data"]["split_strategy"] = strategy_dict
        estado_actual_usuario["expense_data"].pop("excluded_member_ids", None)
        estado_actual_usuario["expense_data"].pop("all_member_ids", None)

        conf_responses, estado_actual_usuario = _next_after_strategy(
            number, estado_actual_usuario, service, member_service
        )
        user_responses.extend(conf_responses)

    elif interactive_id.startswith("exc_"):
        member_id = int(interactive_id[len("exc_") :])
        if member_id not in excluded_ids:
            excluded_ids.append(member_id)
        estado_actual_usuario["expense_data"]["excluded_member_ids"] = excluded_ids
        user_responses.append(_exclusion_list_message(number, all_members, excluded_ids))

    else:
        user_responses.append(_exclusion_list_message(number, all_members, excluded_ids))

    return user_responses, estado_actual_usuario


def handle_waiting_for_amount_for_member(  # pylint: disable=too-many-locals
    number: str,
    estado_actual_usuario: Dict[str, Any],
    text: str,
    message_id: str,
    member_service: MemberService,
    service: Optional[ExpenseService] = None,
) -> Tuple[List[str], Dict[str, Any]]:
    """Queue-based exact amounts: collect one dollar amount per non-payer, then finalise."""
    user_responses = []
    total: float = estado_actual_usuario["expense_data"]["amount"]

    try:
        value = float(text.strip().replace(",", "."))
        if value < 0:
            raise ValueError("El monto no puede ser negativo")

        remaining: List[int] = estado_actual_usuario["expense_data"]["remaining_member_ids"]
        pending: Dict[int, float] = estado_actual_usuario["expense_data"]["pending_amounts"]
        current_id = remaining[0]

        assigned_so_far = sum(pending.values())
        if assigned_so_far + value > total + 0.01:
            raise ValueError(
                f"El total asignado (${format_amount_es(assigned_so_far + value)}) supera el gasto "
                f"(${format_amount_es(total)}). Te quedan ${format_amount_es(total - assigned_so_far)}."
            )

        pending[current_id] = value
        remaining = remaining[1:]
        assigned_so_far = sum(pending.values())

        estado_actual_usuario["expense_data"]["remaining_member_ids"] = remaining
        estado_actual_usuario["expense_data"]["pending_amounts"] = pending

        if remaining:
            next_name = member_service.get_member_name_by_id(remaining[0])
            remaining_amt = round(total - assigned_so_far, 2)
            body = (
                f"💵 ¿Cuánto le corresponde a {next_name}?\n\n"
                f"Total del gasto: ${format_amount_es(total)}\n"
                f"Asignado hasta ahora: ${format_amount_es(assigned_so_far)}\n"
                f"Restante por asignar: ${format_amount_es(remaining_amt)}\n\n"
                "_Podés escribir el monto con punto o coma (ej: 250 o 250,50)._"
            )
            user_responses.append(reply_text_message(number, message_id, body))
        else:
            payer_id = estado_actual_usuario["expense_data"]["payer_id"]
            payer_share = round(total - assigned_so_far, 2)
            if payer_share < -0.01:
                raise ValueError(f"Los montos asignados superan el total del gasto (${format_amount_es(total)})")
            payer_share = max(payer_share, 0.0)

            amounts: Dict[int, float] = {payer_id: payer_share}
            amounts.update({int(mid): amt for mid, amt in pending.items()})

            estado_actual_usuario["expense_data"]["split_strategy"] = {
                "type": "exact",
                "amounts": amounts,
            }
            del estado_actual_usuario["expense_data"]["remaining_member_ids"]
            del estado_actual_usuario["expense_data"]["pending_amounts"]

            conf_responses, estado_actual_usuario = _next_after_strategy(
                number, estado_actual_usuario, service, member_service
            )
            user_responses.extend(conf_responses)

    except ValueError as e:
        error_message = text_message(number, f"❌ {str(e)}")
        user_responses.append(error_message)

    return user_responses, estado_actual_usuario


def handle_waiting_for_percentage(
    number: str,
    estado_actual_usuario: Dict[str, Any],
    text: str,
    member_service: MemberService,
    service: Optional[ExpenseService] = None,
) -> Tuple[List[str], Dict[str, Any]]:
    """handle waiting for percentage"""
    user_responses = []
    print("esperando_porcentaje")
    try:
        payer_percentage = float(text.strip().replace(",", "."))
        payer_id = estado_actual_usuario["expense_data"]["payer_id"]
        all_members = member_service.list_members()
        id_of_not_payer = next(m.id for m in all_members if m.id != payer_id)

        if not 0 <= payer_percentage <= 100:
            raise ValueError("El porcentaje debe estar entre 0 y 100")
        strategy_dict = {
            "type": "percentage",
            "percentages": {
                payer_id: payer_percentage,
                id_of_not_payer: round(100 - payer_percentage, 2),
            },
        }
        estado_actual_usuario["expense_data"]["split_strategy"] = strategy_dict

        conf_responses, estado_actual_usuario = _next_after_strategy(
            number, estado_actual_usuario, service, member_service
        )
        user_responses.extend(conf_responses)

    except ValueError as e:
        error_message = text_message(number, f"Error: {str(e)}. Por favor, ingresa un número entre 0 y 100.")
        user_responses.append(error_message)

    return user_responses, estado_actual_usuario


def handle_waiting_for_percentage_for_member(  # pylint: disable=too-many-locals
    number: str,
    estado_actual_usuario: Dict[str, Any],
    text: str,
    message_id: str,
    member_service: MemberService,
    service: Optional[ExpenseService] = None,
) -> Tuple[List[str], Dict[str, Any]]:
    """N-member percentage: collect one non-payer percentage per turn, then finalise."""
    user_responses = []
    try:
        percentage = float(text.strip().replace(",", "."))
        if not 0 <= percentage <= 100:
            raise ValueError("El porcentaje debe estar entre 0 y 100")

        remaining: List[int] = estado_actual_usuario["expense_data"]["remaining_member_ids"]
        pending: Dict[int, float] = estado_actual_usuario["expense_data"]["pending_percentages"]

        current_id = remaining[0]
        pending[current_id] = percentage
        remaining = remaining[1:]
        total_assigned = sum(pending.values())

        estado_actual_usuario["expense_data"]["remaining_member_ids"] = remaining
        estado_actual_usuario["expense_data"]["pending_percentages"] = pending

        if remaining:
            next_name = member_service.get_member_name_by_id(remaining[0])
            remaining_pct = round(100 - total_assigned, 2)
            body = (
                f"📊 ¿Qué porcentaje le corresponde a {next_name}?\n\n"
                f"Porcentaje restante disponible: {remaining_pct}%\n\n"
                "Por favor, ingresa solo el número sin símbolos\n\n"
                "✨ Ejemplo: 35.0"
            )
            user_responses.append(reply_text_message(number, message_id, body))
        else:
            payer_id = estado_actual_usuario["expense_data"]["payer_id"]
            payer_pct = round(100 - total_assigned, 2)
            if payer_pct < -0.01:
                raise ValueError("Los porcentajes suman más del 100%")
            payer_pct = max(payer_pct, 0.0)

            percentages: Dict[int, float] = {payer_id: payer_pct}
            percentages.update({int(mid): pct for mid, pct in pending.items()})

            estado_actual_usuario["expense_data"]["split_strategy"] = {
                "type": "percentage",
                "percentages": percentages,
            }
            del estado_actual_usuario["expense_data"]["remaining_member_ids"]
            del estado_actual_usuario["expense_data"]["pending_percentages"]

            conf_responses, estado_actual_usuario = _next_after_strategy(
                number, estado_actual_usuario, service, member_service
            )
            user_responses.extend(conf_responses)

    except ValueError as e:
        error_message = text_message(number, f"Error: {str(e)}. Por favor, ingresa un número entre 0 y 100.")
        user_responses.append(error_message)

    return user_responses, estado_actual_usuario


def handle_quick_expense(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    number: str,
    estado_actual_usuario: Dict[str, Any],
    text: str,
    service: Optional[ExpenseService],
    member_service: MemberService,
) -> Tuple[List[str], Dict[str, Any]]:
    """Attempt to parse a free-form expense or loan message via LLM and enter the confirmation flow."""
    current_member = member_service.get_member_by_phone(number)
    if current_member is None:
        msg = text_message(number, "Lo siento, no entendí lo que dijiste. 🤔\n\n¿En qué puedo ayudarte?")
        return [msg], estado_actual_usuario

    members = member_service.list_members()
    member_dicts = [{"id": m.id, "name": m.name} for m in members]
    categories = Category.get_user_categories()

    parsed = parse_quick_expense(
        text=text,
        members=member_dicts,
        categories=categories,
        current_member_id=current_member.id,
    )

    if parsed is None:
        msg = text_message(number, "Lo siento, no entendí lo que dijiste. 🤔\n\n¿En qué puedo ayudarte?")
        return [msg], estado_actual_usuario

    if parsed.is_loan:
        if parsed.recipient_id is None:
            msg = text_message(
                number,
                "Lo siento, no pude identificar a quién le prestaste el dinero. 🤔\n\n¿En qué puedo ayudarte?",
            )
            return [msg], estado_actual_usuario

        estado_actual_usuario["expense_data"]["service"] = "prestar plata"
        estado_actual_usuario["expense_data"]["amount"] = parsed.amount
        estado_actual_usuario["expense_data"]["description"] = parsed.description
        estado_actual_usuario["expense_data"]["category"] = "prestamo"
        estado_actual_usuario["expense_data"]["payer_id"] = parsed.payer_id
        estado_actual_usuario["expense_data"]["date"] = parsed.expense_date.isoformat()
        estado_actual_usuario["expense_data"]["payment_type"] = "debito"
        estado_actual_usuario["expense_data"]["installments"] = 1
        estado_actual_usuario["expense_data"]["currency"] = parsed.currency
        estado_actual_usuario["expense_data"]["split_strategy"] = {
            "type": "percentage",
            "percentages": {parsed.payer_id: 0, parsed.recipient_id: 100},
        }
        return _make_confirmation_response(number, estado_actual_usuario, None, member_service)

    if service is None:
        msg = text_message(number, "Lo siento, no entendí lo que dijiste. 🤔\n\n¿En qué puedo ayudarte?")
        return [msg], estado_actual_usuario

    estado_actual_usuario["expense_data"]["service"] = "cargar gasto"
    estado_actual_usuario["expense_data"]["amount"] = parsed.amount
    estado_actual_usuario["expense_data"]["description"] = parsed.description
    estado_actual_usuario["expense_data"]["category"] = parsed.category
    estado_actual_usuario["expense_data"]["payer_id"] = parsed.payer_id
    estado_actual_usuario["expense_data"]["date"] = parsed.expense_date.isoformat()
    estado_actual_usuario["expense_data"]["currency"] = parsed.currency
    # Recurring expenses are always debit/1 installment regardless of what the parser inferred
    if parsed.is_recurring:
        estado_actual_usuario["expense_data"]["payment_type"] = "debito"
        estado_actual_usuario["expense_data"]["installments"] = 1
    else:
        estado_actual_usuario["expense_data"]["payment_type"] = parsed.payment_type
        estado_actual_usuario["expense_data"]["installments"] = parsed.installments
    estado_actual_usuario["expense_data"]["split_strategy"] = parsed.split_strategy or {"type": "equal"}
    estado_actual_usuario["expense_data"]["from_parser"] = True
    estado_actual_usuario["expense_data"]["is_recurring"] = parsed.is_recurring

    return _make_confirmation_response(number, estado_actual_usuario, service, member_service)


def handle_image_expense(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    number: str,
    estado_actual_usuario: Dict[str, Any],
    image_bytes: bytes,
    mime_type: str,
    service: Optional[ExpenseService],
    member_service: MemberService,
) -> Tuple[List[str], Dict[str, Any]]:
    """Parse an incoming image and drop into the confirmation flow."""
    current_member = member_service.get_member_by_phone(number)
    if current_member is None:
        msg = text_message(number, "Lo siento, no pude identificarte. 🤔")
        return [msg], estado_actual_usuario

    categories = Category.get_user_categories()
    try:
        parsed = parse_image_expense(image_bytes, mime_type, categories)
    except NoExpenseInImage:
        parsed = None

    if parsed is None or parsed.amount is None:
        msg = text_message(
            number,
            "😕 No pude leer el comprobante.\n\n¿Querés cargar el gasto manualmente? Tocá 💰 *Cargar Gasto*.",
        )
        return [msg], estado_actual_usuario

    estado_actual_usuario["expense_data"]["service"] = "cargar gasto"
    estado_actual_usuario["expense_data"]["amount"] = parsed.amount
    estado_actual_usuario["expense_data"]["description"] = parsed.description
    estado_actual_usuario["expense_data"]["category"] = parsed.category
    estado_actual_usuario["expense_data"]["payer_id"] = current_member.id
    estado_actual_usuario["expense_data"]["date"] = parsed.expense_date.isoformat()
    estado_actual_usuario["expense_data"]["payment_type"] = parsed.payment_type
    estado_actual_usuario["expense_data"]["installments"] = parsed.installments
    estado_actual_usuario["expense_data"]["split_strategy"] = {"type": "equal"}
    estado_actual_usuario["expense_data"]["from_parser"] = True
    estado_actual_usuario["expense_data"]["currency"] = parsed.currency

    prefix = "✅ Esto encontré en la imagen:" if parsed.confidence == "high" else "⚠️ No estoy seguro de todo, revisá:"
    return _make_confirmation_response(number, estado_actual_usuario, service, member_service, header_prefix=prefix)


# ---------------------------------------------------------------------------
# Edit-field flow — shown on LLM-generated summaries (image + quick-expense)
# ---------------------------------------------------------------------------

_EDITABLE_FIELDS = [
    ("edit_monto", "💰 Monto"),
    ("edit_descripcion", "💬 Descripción"),
    ("edit_fecha", "📅 Fecha"),
    ("edit_categoria", "📂 Categoría"),
    ("edit_pagador", "👤 Pagador"),
    ("edit_tipo_pago", "💳 Tipo de pago"),
    ("edit_grupo", "🏠 Grupo"),
]


def _field_edit_menu(
    number: str,
    expense_data: Optional[Dict[str, Any]] = None,
    is_multi_group: bool = False,
    is_personal: bool = False,
) -> str:
    """Return a list-reply message with the editable expense fields."""
    is_recurring = bool(expense_data and expense_data.get("is_recurring"))
    is_loan = bool(
        expense_data and (expense_data.get("service") == "prestar plata" or expense_data.get("category") == "prestamo")
    )
    fields = [
        (fid, label)
        for fid, label in _EDITABLE_FIELDS
        if not (is_recurring and fid == "edit_tipo_pago")
        if not (not is_multi_group and fid == "edit_grupo")
        if not (is_personal and fid == "edit_pagador")
        if not (is_loan and fid in ("edit_categoria", "edit_tipo_pago"))
    ]
    rows = [{"id": fid, "title": label, "description": ""} for fid, label in fields]
    return json.dumps(
        {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": number,
            "type": "interactive",
            "interactive": {
                "type": "list",
                "body": {"text": "¿Qué campo querés editar?"},
                "footer": {"text": "⚙️ Admin Gastos Compartidos ⚙️"},
                "action": {"button": "Ver Campos", "sections": [{"title": "Campos", "rows": rows}]},
            },
        }
    )


def handle_waiting_for_field_selection(  # pylint: disable=too-many-return-statements
    number: str,
    estado_actual_usuario: Dict[str, Any],
    interactive_id: Optional[str],
    member_service: MemberService,
    groups: Optional[List[Any]] = None,
) -> Tuple[List[str], Dict[str, Any]]:
    """User picked which field to edit from the edit menu."""
    if not interactive_id or not interactive_id.startswith("edit_"):
        msg = text_message(number, "Por favor seleccioná un campo de la lista.")
        return [msg], estado_actual_usuario

    field_id = interactive_id  # e.g. "edit_monto"

    if field_id == "edit_categoria":
        estado_actual_usuario["estado"] = "esperando_nueva_categoria_edicion"
        return [category_select_message(number)], estado_actual_usuario

    if field_id == "edit_pagador":
        members = member_service.list_members()
        options = [m.name for m in members]
        member_ids = [m.id for m in members]
        estado_actual_usuario["expense_data"]["_edit_member_ids"] = member_ids
        msg = member_select_message(
            number, options, "👤 ¿Quién pagó el gasto?", "⚙️ Admin Gastos Compartidos ⚙️", "edit_pag"
        )
        estado_actual_usuario["estado"] = "esperando_nuevo_pagador_edicion"
        return [msg], estado_actual_usuario

    if field_id == "edit_tipo_pago":
        msg = button_reply_message(
            number,
            ["💳 Débito", "💳 Crédito 1 cuota", "💳 Crédito en cuotas"],
            "¿Cómo se pagó?",
            "⚙️ Admin Gastos Compartidos ⚙️",
            "edit_pago",
        )
        estado_actual_usuario["estado"] = "esperando_nuevo_tipo_pago_edicion"
        return [msg], estado_actual_usuario

    if field_id == "edit_recurrencia":
        current_recurring = estado_actual_usuario["expense_data"].get("is_recurring", False)
        current_label = "mensual ✅" if current_recurring else "única vez"
        msg = button_reply_message(
            number,
            ["🔁 Repite cada mes", "1️⃣ Una sola vez"],
            f"¿Este gasto es recurrente?\nActual: {current_label}",
            "⚙️ Admin Gastos Compartidos ⚙️",
            "edit_recur",
        )
        estado_actual_usuario["estado"] = "esperando_nueva_recurrencia_edicion"
        return [msg], estado_actual_usuario

    if field_id == "edit_grupo":
        groups = groups or []
        estado_actual_usuario["estado"] = "esperando_grupo_edicion"
        return [group_selector_message(number, groups)], estado_actual_usuario

    # Free-text fields: monto, descripcion, fecha
    prompts = {
        "edit_monto": "💰 Ingresá el nuevo monto:\n\n✨ Ejemplo: 1500 o 1500,50",
        "edit_descripcion": "💬 Ingresá la nueva descripción:",
        "edit_fecha": (
            "📅 Ingresá la nueva fecha:\n\n" "_Podés escribir: hoy, ayer, DD/MM/AAAA, DD-MM-AAAA, DD/MM o DD-MM_"
        ),
    }
    prompt_text = prompts.get(field_id, "Ingresá el nuevo valor:")
    estado_actual_usuario["expense_data"]["_editing_field"] = field_id
    estado_actual_usuario["estado"] = "esperando_nuevo_valor_campo"
    return [text_message(number, prompt_text)], estado_actual_usuario


def handle_waiting_for_group_edit(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    number: str,
    estado_actual_usuario: Dict[str, Any],
    interactive_id: Optional[str],
    groups: List[Any],
    service: Optional["ExpenseService"],
    member_service: MemberService,
) -> Tuple[List[str], Dict[str, Any]]:
    """User selected a new group from the edit-group selector."""
    if interactive_id and interactive_id.startswith("grp_"):
        try:
            selected_id = int(interactive_id.split("_")[1])
            group = next((g for g in groups if g.id == selected_id), None)
            if group:
                estado_actual_usuario["group_id"] = group.id
                estado_actual_usuario["group_name"] = group.name
                return _apply_field_edit_and_confirm(number, estado_actual_usuario, service, member_service)
        except (ValueError, IndexError):
            pass
    msg = text_message(number, "Por favor seleccioná un grupo de la lista.")
    return [msg], estado_actual_usuario


def _apply_field_edit_and_confirm(
    number: str,
    estado_actual_usuario: Dict[str, Any],
    service: Optional[ExpenseService],
    member_service: MemberService,
) -> Tuple[List[str], Dict[str, Any]]:
    """After any field edit, show the updated summary and return to confirmation."""
    estado_actual_usuario["expense_data"].pop("_editing_field", None)
    estado_actual_usuario["expense_data"].pop("_edit_member_ids", None)
    return _make_confirmation_response(number, estado_actual_usuario, service, member_service)


def handle_waiting_for_new_value(
    number: str,
    estado_actual_usuario: Dict[str, Any],
    text: str,
    service: Optional[ExpenseService],
    member_service: MemberService,
) -> Tuple[List[str], Dict[str, Any]]:
    """Handle free-text input for monto / descripcion / fecha edits."""
    field_id = estado_actual_usuario["expense_data"].get("_editing_field", "")

    if field_id == "edit_monto":
        try:
            amount, currency = _parse_amount_with_currency(text)
            if amount <= 0:
                raise ValueError("non-positive")
            estado_actual_usuario["expense_data"]["amount"] = amount
            estado_actual_usuario["expense_data"]["currency"] = currency
        except ValueError:
            return [
                text_message(number, "❌ Monto inválido. Ingresá un número, ej: 1500 o 1500,50")
            ], estado_actual_usuario

    elif field_id == "edit_descripcion":
        desc = text.strip()
        if not desc:
            return [text_message(number, "❌ La descripción no puede estar vacía.")], estado_actual_usuario
        estado_actual_usuario["expense_data"]["description"] = desc

    elif field_id == "edit_fecha":
        try:
            parsed_date = parse_user_date(text.strip())
            estado_actual_usuario["expense_data"]["date"] = parsed_date.isoformat()
        except ValueError:
            return [
                text_message(number, "❌ Fecha inválida. Usá: hoy, ayer, DD/MM/AAAA, DD-MM-AAAA, DD/MM o DD-MM")
            ], estado_actual_usuario

    return _apply_field_edit_and_confirm(number, estado_actual_usuario, service, member_service)


def handle_waiting_for_new_category(
    number: str,
    estado_actual_usuario: Dict[str, Any],
    interactive_id: Optional[str],
    service: Optional[ExpenseService],
    member_service: MemberService,
) -> Tuple[List[str], Dict[str, Any]]:
    """Handle category selection during an edit."""
    if interactive_id and interactive_id.startswith("cat_"):
        category = interactive_id[len("cat_") :]
        estado_actual_usuario["expense_data"]["category"] = category
        return _apply_field_edit_and_confirm(number, estado_actual_usuario, service, member_service)
    return [text_message(number, "Por favor seleccioná una categoría de la lista.")], estado_actual_usuario


def handle_waiting_for_new_payer(
    number: str,
    estado_actual_usuario: Dict[str, Any],
    text: str,
    interactive_id: Optional[str],
    service: Optional[ExpenseService],
    member_service: MemberService,
) -> Tuple[List[str], Dict[str, Any]]:
    """Handle payer selection during an edit."""
    member_ids: List[int] = estado_actual_usuario["expense_data"].get("_edit_member_ids", [])
    members = member_service.list_members()

    selected_id: Optional[int] = None
    if interactive_id and interactive_id.startswith("edit_pag_"):
        try:
            idx = int(interactive_id.split("_")[-1]) - 1
            if 0 <= idx < len(members):
                selected_id = members[idx].id
        except (ValueError, IndexError):
            pass

    if selected_id is None:
        # Fallback: name match
        lower = text.strip().lower()
        for m in members:
            if m.name.lower() == lower:
                selected_id = m.id
                break

    if selected_id is None:
        return [
            text_message(number, "No encontré ese miembro. Por favor seleccioná de la lista.")
        ], estado_actual_usuario

    estado_actual_usuario["expense_data"]["payer_id"] = selected_id
    _ = member_ids  # consumed
    return _apply_field_edit_and_confirm(number, estado_actual_usuario, service, member_service)


def handle_waiting_for_new_payment_type(
    number: str,
    estado_actual_usuario: Dict[str, Any],
    text: str,
    interactive_id: Optional[str],
    service: Optional[ExpenseService],
    member_service: MemberService,
) -> Tuple[List[str], Dict[str, Any]]:
    """Handle payment type selection during an edit."""
    is_credit_single = interactive_id == "edit_pago_btn_2" or "1 cuota" in text.lower()
    is_credit_multi = interactive_id == "edit_pago_btn_3" or ("cuota" in text.lower() and "1 cuota" not in text.lower())

    if is_credit_single:
        estado_actual_usuario["expense_data"]["payment_type"] = "credito"
        estado_actual_usuario["expense_data"]["installments"] = 1
    elif is_credit_multi:
        # Ask how many installments before going to the summary
        estado_actual_usuario["expense_data"]["payment_type"] = "credito"
        estado_actual_usuario["editing_cuotas_from_edit"] = True
        estado_actual_usuario["estado"] = "esperando_cuotas"
        msg = text_message(number, "🔢 ¿En cuántas cuotas?")
        return [msg], estado_actual_usuario
    else:
        estado_actual_usuario["expense_data"]["payment_type"] = "debito"
        estado_actual_usuario["expense_data"]["installments"] = 1

    return _apply_field_edit_and_confirm(number, estado_actual_usuario, service, member_service)


def _next_after_strategy(
    number: str,
    estado_actual_usuario: Dict[str, Any],
    service: Optional[ExpenseService],
    member_service: MemberService,
) -> Tuple[List[str], Dict[str, Any]]:
    """After all strategy data is collected, either ask recurrence (step-by-step)
    or go straight to confirmation (parser/image/recurring flow where recurrence is already known)."""
    from_parser = estado_actual_usuario["expense_data"].get("from_parser", False)
    is_recurring_flow = estado_actual_usuario["expense_data"].get("service") == "gasto recurrente"
    if from_parser or is_recurring_flow:
        return _make_confirmation_response(number, estado_actual_usuario, service, member_service)
    return _ask_recurrencia(number, estado_actual_usuario)


def _ask_recurrencia(
    number: str,
    estado_actual_usuario: Dict[str, Any],
) -> Tuple[List[str], Dict[str, Any]]:
    """Ask whether the expense repeats every month, then go to confirmation."""
    msg = button_reply_message(
        number,
        ["🔁 Repite cada mes", "1️⃣ Una sola vez"],
        "¿Este gasto se repite todos los meses?",
        "⚙️ Admin Gastos Compartidos ⚙️",
        "sed_recur",
    )
    estado_actual_usuario["estado"] = "esperando_recurrencia"
    return [msg], estado_actual_usuario


def handle_waiting_for_recurrencia(
    number: str,
    estado_actual_usuario: Dict[str, Any],
    text: str,
    interactive_id: Optional[str],
    service: Optional[ExpenseService],
    member_service: MemberService,
) -> Tuple[List[str], Dict[str, Any]]:
    """User answered the recurrence question — record and proceed to confirmation."""
    text_lower = text.lower()
    is_recurring = (
        interactive_id == "sed_recur_btn_1"
        or "repite" in text_lower
        or "mensual" in text_lower
        or "cada mes" in text_lower
    )
    estado_actual_usuario["expense_data"]["is_recurring"] = is_recurring
    return _make_confirmation_response(number, estado_actual_usuario, service, member_service)


def handle_waiting_for_new_recurrencia_edicion(
    number: str,
    estado_actual_usuario: Dict[str, Any],
    text: str,
    interactive_id: Optional[str],
    service: Optional[ExpenseService],
    member_service: MemberService,
) -> Tuple[List[str], Dict[str, Any]]:
    """Handle recurrence toggle during an edit."""
    text_lower = text.lower()
    is_recurring = (
        interactive_id == "edit_recur_btn_1"
        or "repite" in text_lower
        or "mensual" in text_lower
        or "cada mes" in text_lower
    )
    estado_actual_usuario["expense_data"]["is_recurring"] = is_recurring
    return _apply_field_edit_and_confirm(number, estado_actual_usuario, service, member_service)


def _make_confirmation_response(  # pylint: disable=too-many-locals
    number: str,
    estado_actual_usuario: Dict[str, Any],
    service: Optional[ExpenseService],
    member_service: MemberService,
    header_prefix: Optional[str] = None,
) -> Tuple[List[str], Dict[str, Any]]:
    """Check for duplicates then build either a duplicate warning or the normal confirmation message.

    Sets estado to 'esperando_confirmacion_duplicado' or 'esperando_confirmacion'.
    """
    expense_data = estado_actual_usuario["expense_data"]
    is_loan = expense_data.get("service") == "prestar plata" or expense_data.get("category") == "prestamo"

    if not is_loan and service is not None:
        try:
            expense_date = date.fromisoformat(expense_data["date"])
            similar = service.find_similar_expenses(
                year=expense_date.year,
                month=expense_date.month,
                amount=expense_data["amount"],
                description=expense_data["description"],
                expense_date=expense_date,
                currency=expense_data.get("currency", "ARS"),
            )
        except (ValueError, KeyError, TypeError):
            similar = []

        if similar:
            dup = similar[0]
            dup_date_str = dup.date.isoformat() if hasattr(dup.date, "isoformat") else str(dup.date)
            payer_name = member_service.get_member_name_by_id(dup.payer_id)
            warning = (
                "⚠️ *Encontré un gasto similar cargado previamente:*\n\n"
                f"💬 {dup.description.capitalize()}\n"
                f"💰 {'US$ ' if getattr(dup, 'currency', 'ARS') == 'USD' else '$'}{format_amount_es(dup.amount)}\n"
                f"📅 {format_date_es(dup_date_str)}\n"
                f"🏷️ {format_category_es(dup.category)}\n"
                f"💳 {format_payment_type_es(dup.payment_type, dup.installments)}\n"
                f"👤 {payer_name}\n\n"
                "¿Querés cargar el gasto de todos modos?"
            )
            dup_msg = button_reply_message(
                number,
                ["✅ Sí, agregar igual", "❌ No, cancelar"],
                warning,
                "⚙️ Admin Gastos Compartidos ⚙️",
                "sed_dup",
            )
            estado_actual_usuario["estado"] = "esperando_confirmacion_duplicado"
            return [dup_msg], estado_actual_usuario

    group_name = estado_actual_usuario.get("group_name", "")
    _is_personal = service is not None and service.is_personal_group()
    summary = get_expense_summary(expense_data, member_service, group_name=group_name, is_personal=_is_personal)
    if header_prefix:
        summary = f"{header_prefix}\n\n{summary}"

    is_recurring_edit = expense_data.get("is_recurring_edit", False)

    if is_loan:
        body = f"{summary}\n¿Confirmas que los datos son correctos?"
        options = ["✅ Sí, crear préstamo", "❌ No, cancelar", "✏️ Editar campo"]
    elif is_recurring_edit:
        body = f"{summary}\n\n¿Guardás los cambios en el gasto recurrente?"
        options = ["✅ Sí, guardar cambios", "❌ No, cancelar", "✏️ Editar campo"]
    else:
        body = f"{summary}\n\n¿Confirmas que los datos son correctos?"
        options = ["✅ Sí, crear gasto", "❌ No, cancelar"]

    if not is_loan and not is_recurring_edit:
        options.append("✏️ Editar campo")

    msg = button_reply_message(number, options, body, "⚙️ Admin Gastos Compartidos ⚙️", "sed1")
    estado_actual_usuario["estado"] = "esperando_confirmacion"
    return [msg], estado_actual_usuario


def handle_waiting_for_duplicate_confirmation(
    number: str,
    estado_actual_usuario: Dict[str, Any],
    text: str,
    service: Optional[ExpenseService],
    member_service: MemberService,
    interactive_id: Optional[str] = None,
) -> Tuple[List[str], Dict[str, Any]]:
    """User responded to the duplicate-expense warning — proceed or cancel."""
    user_responses = []

    # Button ID "sed_dup_btn_1" = "Sí, agregar igual"
    confirmed = interactive_id == "sed_dup_btn_1" or "agregar igual" in text.lower()

    if confirmed:
        conf_responses, estado_actual_usuario = _make_confirmation_response(
            number, estado_actual_usuario, None, member_service
        )
        user_responses.extend(conf_responses)
    else:
        body = "Gasto cancelado. ¿Deseas realizar otra operación?"
        options = ["🏠 Ir al Inicio", "👋 No gracias"]
        reply_button_data = button_reply_message(number, options, body, "⚙️ Admin Gastos Compartidos ⚙️", "sed1")
        user_responses.append(reply_button_data)
        clean_estado_usuario(estado_actual_usuario)

    return user_responses, estado_actual_usuario


def _save_recurring_edit(
    estado_actual_usuario: Dict[str, Any],
    template_id: int,
    recurring_repo: "RecurringGroupExpenseRepository",
) -> None:
    """Persist expense_data edits back to the recurring template and clear future instances."""
    expense_data = estado_actual_usuario["expense_data"]
    payment_type = (
        PaymentType.CREDIT
        if expense_data.get("payment_type") in ("credito", "crédito", "credit")
        else PaymentType.DEBIT
    )
    split_dict = expense_data.get("split_strategy") or {"type": "equal"}
    split_strategy = SplitStrategySchema(**split_dict)

    # Derive start_year/start_month from the representative date stored during edit setup
    try:
        rep_date = date.fromisoformat(str(expense_data.get("date", date.today().isoformat())))
    except ValueError:
        rep_date = date.today()

    update_data = RecurringGroupExpenseUpdate(
        description=expense_data.get("description"),
        amount=expense_data.get("amount"),
        category=expense_data.get("category"),
        payer_id=expense_data.get("payer_id"),
        payment_type=payment_type,
        split_strategy=split_strategy,
        start_year=rep_date.year,
        start_month=rep_date.month,
    )
    recurring_repo.update(template_id, update_data)
    # Invalidate any future pre-materialised instances so they regenerate with new data
    today = date.today()
    recurring_repo.delete_instances_from_month_onwards(template_id, today.year, today.month)


def handle_waiting_for_confirmation(  # pylint: disable=too-many-locals,too-many-arguments,too-many-positional-arguments
    number: str,
    estado_actual_usuario: Dict[str, Any],
    text: str,
    service: ExpenseService,
    member_service: MemberService,
    interactive_id: Optional[str] = None,
    recurring_repo: Optional["RecurringGroupExpenseRepository"] = None,
    groups: Optional[List[Any]] = None,
    push_service: Optional[Any] = None,
) -> Tuple[List[str], Dict[str, Any]]:
    """handle waiting for confirmation"""
    user_responses = []

    is_edit = interactive_id == "sed1_btn_3" or "editar" in text.lower()
    if is_edit:
        _expense_is_personal = bool(estado_actual_usuario.get("expense_data", {}).get("is_personal"))
        estado_actual_usuario["estado"] = "esperando_campo_a_editar"
        return [
            _field_edit_menu(
                number,
                estado_actual_usuario.get("expense_data"),
                is_multi_group=len(groups or []) > 1,
                is_personal=_expense_is_personal,
            )
        ], estado_actual_usuario

    is_recurring_edit = estado_actual_usuario["expense_data"].get("is_recurring_edit", False)
    text_lower = text.lower()
    confirmed = "crear" in text_lower or "guardar" in text_lower or interactive_id == "sed1_btn_1"

    if confirmed:
        if is_recurring_edit:
            # Save changes back to the recurring template instead of creating a new expense
            template_id = estado_actual_usuario["expense_data"].get("selected_recurring_id")
            if template_id is not None and recurring_repo is not None:
                try:
                    _save_recurring_edit(estado_actual_usuario, template_id, recurring_repo)
                except Exception as exc:  # pylint: disable=broad-except
                    print(f"Failed to save recurring template edit {template_id}: {exc}")
            clean_estado_usuario(estado_actual_usuario)
            body = "✅ ¡Gasto recurrente actualizado correctamente!\n\n¿Deseas realizar otra operación?"
            options = ["🏠 Ir al Inicio", "👋 No gracias"]
            reply_button_data = button_reply_message(number, options, body, "⚙️ Admin Gastos Compartidos ⚙️", "sed1")
            user_responses.append(reply_button_data)
        else:
            split_strategy = estado_actual_usuario["expense_data"]["split_strategy"]
            try:
                create_expense(
                    number,
                    estado_actual_usuario,
                    service,
                    split_strategy_dict=split_strategy,
                    member_service=member_service,
                    recurring_repo=recurring_repo,
                    push_service=push_service,
                )
                clean_estado_usuario(estado_actual_usuario)
                body = "✨ ¡Genial! El gasto ha sido registrado exitosamente.\n\n¿Deseas realizar otra operación?"
                options = ["🏠 Ir al Inicio", "👋 No gracias"]
                footer = "⚙️ Admin Gastos Compartidos ⚙️"
                reply_button_data = button_reply_message(number, options, body, footer, "sed1")
                user_responses.append(reply_button_data)
            except ValueError as exc:
                if "está saldado" in str(exc):
                    expense_date = date.fromisoformat(estado_actual_usuario["expense_data"]["date"])
                    month_str = month_name_es(expense_date.month)
                    estado_actual_usuario["estado"] = "esperando_respuesta_mes_saldado"
                    body = f"⚠️ El balance de *{month_str} {expense_date.year}* está saldado.\n\n¿Qué querés hacer?"
                    reply_button_data = button_reply_message(
                        number,
                        ["🔓 Reabrir el mes", "📅 Cambiar la fecha"],
                        body,
                        "⚙️ Admin Gastos Compartidos ⚙️",
                        "sed_settled",
                    )
                    user_responses.append(reply_button_data)
                else:
                    raise

    else:  # Cancelled
        body = "Gasto cancelado. ¿Deseas realizar otra operación?"
        options = ["🏠 Ir al Inicio", "👋 No gracias"]
        footer = "⚙️ Admin Gastos Compartidos ⚙️"

        reply_button_data = button_reply_message(number, options, body, footer, "sed1")
        user_responses.append(reply_button_data)

        clean_estado_usuario(estado_actual_usuario)

    return user_responses, estado_actual_usuario


def handle_waiting_for_settled_response(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    number: str,
    estado_actual_usuario: Dict[str, Any],
    text: str,
    service: ExpenseService,
    member_service: MemberService,
    interactive_id: Optional[str] = None,
    push_service: Optional[Any] = None,
) -> Tuple[List[str], Dict[str, Any]]:
    """User chose to reopen the month or change the date after a settled-month error."""
    user_responses = []
    reopening = interactive_id == "sed_settled_btn_1" or "reabrir" in text.lower()
    change_date = interactive_id == "sed_settled_btn_2" or "cambiar" in text.lower()

    if reopening:
        expense_date = date.fromisoformat(estado_actual_usuario["expense_data"]["date"])
        try:
            service.unsettle_monthly_share(expense_date.year, expense_date.month)
        except Exception:  # pylint: disable=broad-except
            pass
        split_strategy = estado_actual_usuario["expense_data"]["split_strategy"]
        try:
            create_expense(
                number,
                estado_actual_usuario,
                service,
                split_strategy_dict=split_strategy,
                member_service=member_service,
                push_service=push_service,
            )
            clean_estado_usuario(estado_actual_usuario)
            body = "✨ ¡El mes fue reabierto y el gasto registrado exitosamente!\n\n¿Deseas realizar otra operación?"
        except Exception:  # pylint: disable=broad-except
            clean_estado_usuario(estado_actual_usuario)
            body = "❌ No se pudo registrar el gasto. Intentalo de nuevo."
        options = ["🏠 Ir al Inicio", "👋 No gracias"]
        user_responses.append(button_reply_message(number, options, body, "⚙️ Admin Gastos Compartidos ⚙️", "sed1"))

    elif change_date:
        estado_actual_usuario["estado"] = "esperando_fecha_gasto_saldado"
        body = (
            "📅 ¿Cuál es la nueva fecha del gasto?\n\n"
            "_o escribí la fecha:_\n"
            "_DD/MM/AAAA, DD-MM-AAAA, DD-MM o DD/MM (año actual)_"
        )
        user_responses.append(
            button_reply_message(number, ["Hoy", "Ayer"], body, "⚙️ Admin Gastos Compartidos ⚙️", "sed_fecha_s")
        )

    else:
        expense_date = date.fromisoformat(estado_actual_usuario["expense_data"]["date"])
        month_str = month_name_es(expense_date.month)
        body = f"⚠️ El balance de *{month_str} {expense_date.year}* está saldado.\n\n" "¿Qué querés hacer?"
        user_responses.append(
            button_reply_message(
                number,
                ["🔓 Reabrir el mes", "📅 Cambiar la fecha"],
                body,
                "⚙️ Admin Gastos Compartidos ⚙️",
                "sed_settled",
            )
        )

    return user_responses, estado_actual_usuario


def handle_waiting_for_settled_date(
    number: str,
    estado_actual_usuario: Dict[str, Any],
    text: str,
    service: ExpenseService,
    member_service: MemberService,
) -> Tuple[List[str], Dict[str, Any]]:
    """User entered a new date after choosing to change it on a settled month."""
    user_responses = []
    try:
        new_date = parse_user_date(text)
        estado_actual_usuario["expense_data"]["date"] = new_date.isoformat()
        conf_responses, estado_actual_usuario = _make_confirmation_response(
            number, estado_actual_usuario, service, member_service
        )
        user_responses.extend(conf_responses)
    except ValueError:
        user_responses.append(
            text_message(
                number,
                "❌ No pude entender la fecha. Podés escribir _hoy_, _ayer_, "
                "o una fecha como _15/03/2025_, _15-03-2025_ o _15-03_.",
            )
        )
    return user_responses, estado_actual_usuario


def handle_no_thanks(
    number: str, estado_actual_usuario: Dict[str, Any], message_id: str
) -> Tuple[List[str], Dict[str, Any]]:
    """handle goodbye"""
    user_responses = []

    body = "👋 ¡Gracias por usar Jirens Shared Expenses! ¡Hasta pronto! ✨"
    reply_text = reply_text_message(number, message_id, body)
    user_responses.append(reply_text)

    estado_actual_usuario = clean_estado_usuario(estado_actual_usuario)

    return user_responses, estado_actual_usuario


def _parse_month_year(text: str) -> Tuple[int, int]:
    """Parse MM/AAAA or MM-AAAA into (year, month). Raises ValueError on bad input."""
    normalized = text.strip().replace("-", "/")
    parts = normalized.split("/")
    if len(parts) != 2:
        raise ValueError(f"Formato inválido: {text!r}")
    month = int(parts[0])
    year = int(parts[1])
    if not (1 <= month <= 12) or year < 2020:
        raise ValueError(f"Fecha inválida: {text!r}")
    return year, month


# ─── Personal recurring expense flow ───────────────────────────────────────────


def handle_personal_recurring_expense(
    number: str, estado_actual_usuario: Dict[str, Any], message_id: str
) -> Tuple[List[str], Dict[str, Any]]:
    """Start the personal recurring expense flow (no payment type, no payer, no split)."""
    estado_actual_usuario["expense_data"]["service"] = "gasto recurrente personal"
    estado_actual_usuario["expense_data"]["is_personal"] = True
    body = "🔁 *Gasto Recurrente Personal* — ¿Cuál es el monto?\n\nIngresá el valor sin símbolos\n✨ Ejemplo: 1234,56"
    reply = reply_text_message(number, message_id, body)
    estado_actual_usuario["estado"] = "esperando_monto"
    return [reply], estado_actual_usuario


def handle_waiting_for_personal_recurring_start_month(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    number: str,
    estado_actual_usuario: Dict[str, Any],
    text: str,
    message_id: str,
    service: Optional[ExpenseService],
    member_service: MemberService,
) -> Tuple[List[str], Dict[str, Any]]:
    """Parse MM/AAAA start month for personal recurring expense, then show confirmation."""
    user_responses = []
    try:
        year, month = _parse_month_year(text)
    except ValueError:
        user_responses.append(
            text_message(number, "❌ No pude entender el mes. Escribí en formato MM/AAAA, ej: 06/2026")
        )
        return user_responses, estado_actual_usuario

    estado_actual_usuario["expense_data"]["start_year"] = year
    estado_actual_usuario["expense_data"]["start_month"] = month
    # Use start month as the expense date for summary display
    estado_actual_usuario["expense_data"]["date"] = f"{year}-{month:02d}-01"

    expense_data = estado_actual_usuario["expense_data"]
    rec_currency_sym = "US$ " if expense_data.get("currency", "ARS") == "USD" else "$"
    summary_lines = [
        "🔁 *Gasto Recurrente Personal*",
        f"💬 Descripción: {expense_data.get('description', '')}",
        f"💰 Monto: {rec_currency_sym}{format_amount_es(expense_data.get('amount', 0))}",
        f"📂 Categoría: {format_category_es(expense_data.get('category', ''))}",
        f"📅 Desde: {month_name_es(month)} {year}",
    ]
    summary = "\n".join(summary_lines)
    body = f"{summary}\n\n¿Confirmas que los datos son correctos?"
    options = ["✅ Sí, crear gasto", "❌ No, cancelar"]
    msg = button_reply_message(number, options, body, "⚙️ Admin Gastos Compartidos ⚙️", "sed_prec")
    estado_actual_usuario["estado"] = "esperando_confirmacion_recurrente_personal"
    user_responses.append(msg)
    return user_responses, estado_actual_usuario


def handle_personal_recurring_confirmation(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    number: str,
    estado_actual_usuario: Dict[str, Any],
    text: str,
    interactive_id: Optional[str],
    service: Optional[ExpenseService],
    member_service: MemberService,
    recurring_personal_repo: "RecurringPersonalExpenseRepository",
) -> Tuple[List[str], Dict[str, Any]]:
    """Save or cancel a personal recurring expense."""
    user_responses = []
    confirmed = interactive_id == "sed_prec_btn_1" or "crear" in text.lower() or "confirmar" in text.lower()

    if confirmed and service is not None:
        expense_data = estado_actual_usuario["expense_data"]
        member = member_service.get_member_by_phone(number)
        if member is None:
            user_responses.append(text_message(number, "❌ No se pudo identificar al miembro. Intentá de nuevo."))
            return user_responses, estado_actual_usuario
        try:
            template = recurring_personal_repo.create(
                personal_group_id=service.group_id,
                owner_member_id=member.id,
                label=expense_data.get("description", ""),
                amount=float(expense_data.get("amount", 0)),
                category_name=expense_data.get("category", "otros"),
                start_year=expense_data.get("start_year"),
                start_month=expense_data.get("start_month"),
            )
            recurring_personal_repo.upsert_instance(
                personal_group_id=service.group_id,
                recurring_expense_id=template.id,
                year=expense_data["start_year"],
                month=expense_data["start_month"],
                label=template.label,
                amount=template.amount,
                category_name=template.category_name,
            )
            clean_estado_usuario(estado_actual_usuario)
            body = "✨ ¡Gasto recurrente personal creado exitosamente!\n\n¿Deseas realizar otra operación?"
        except Exception as exc:  # pylint: disable=broad-except
            print(f"Error creating personal recurring expense: {exc}")
            body = "❌ Ocurrió un error al guardar el gasto. Intentá de nuevo."
            clean_estado_usuario(estado_actual_usuario)
    else:
        clean_estado_usuario(estado_actual_usuario)
        body = "Gasto cancelado. ¿Deseas realizar otra operación?"

    options = ["🏠 Ir al Inicio", "👋 No gracias"]
    user_responses.append(button_reply_message(number, options, body, "⚙️ Admin Gastos Compartidos ⚙️", "sed1"))
    return user_responses, estado_actual_usuario


# ─── Income flow ────────────────────────────────────────────────────────────────


def handle_income_menu(
    number: str, estado_actual_usuario: Dict[str, Any], message_id: str
) -> Tuple[List[str], Dict[str, Any]]:
    """Ask whether the income is one-time or recurring."""
    estado_actual_usuario["expense_data"]["service"] = "ingreso"
    body = "💰 ¿Qué tipo de ingreso querés registrar?"
    options = ["💵 Único (este mes)", "🔁 Recurrente"]
    msg = button_reply_message(number, options, body, "⚙️ Admin Gastos Compartidos ⚙️", "sed_inc")
    estado_actual_usuario["estado"] = "esperando_tipo_ingreso"
    return [msg], estado_actual_usuario


def handle_waiting_for_income_type(
    number: str,
    estado_actual_usuario: Dict[str, Any],
    interactive_id: Optional[str],
    message_id: str,
) -> Tuple[List[str], Dict[str, Any]]:
    """Route to variable or recurring income based on button press."""
    user_responses = []
    text_id = (interactive_id or "").lower()
    if "sed_inc_btn_2" in text_id or "recurrente" in text_id:
        estado_actual_usuario["expense_data"]["income_type"] = "recurring"
    else:
        estado_actual_usuario["expense_data"]["income_type"] = "variable"

    body = "💰 ¿Cuál es el monto del ingreso?\n\n✨ Ejemplo: 5000 o 5000,50"
    reply = reply_text_message(number, message_id, body)
    user_responses.append(reply)
    estado_actual_usuario["estado"] = "esperando_monto_ingreso"
    return user_responses, estado_actual_usuario


def handle_waiting_for_income_amount(
    number: str, estado_actual_usuario: Dict[str, Any], message_id: str, text: str
) -> Tuple[List[str], Dict[str, Any]]:
    """Parse income amount, then ask for label."""
    user_responses = []
    try:
        amount = float(text.strip().replace(",", "."))
        estado_actual_usuario["expense_data"]["income_amount"] = amount
        body = "🏷️ ¿Cómo llamamos a este ingreso?\n\n✨ Ejemplo: Sueldo, Freelance, Alquiler"
        user_responses.append(reply_text_message(number, message_id, body))
        estado_actual_usuario["estado"] = "esperando_descripcion_ingreso"
    except ValueError:
        user_responses.append(
            text_message(number, "❌ El monto no es válido. Ingresá solo números, ej: 5000 o 5000,50")
        )
    return user_responses, estado_actual_usuario


def handle_waiting_for_income_label(
    number: str, estado_actual_usuario: Dict[str, Any], message_id: str, text: str
) -> Tuple[List[str], Dict[str, Any]]:
    """Save income label. Routing: variable → confirmation, recurring → ask start month."""
    user_responses = []
    estado_actual_usuario["expense_data"]["income_label"] = text

    if estado_actual_usuario["expense_data"].get("income_type") == "recurring":
        body = "📅 ¿Desde qué mes empieza este ingreso?\n\nEscribí en formato MM/AAAA\n✨ Ejemplo: 06/2026"
        user_responses.append(reply_text_message(number, message_id, body))
        estado_actual_usuario["estado"] = "esperando_mes_inicio_ingreso"
    else:
        # Variable income → show confirmation for current month
        amount = estado_actual_usuario["expense_data"].get("income_amount", 0)
        label = text
        summary = (
            "💰 *Ingreso a registrar:*\n"
            f"🏷️ Descripción: {label}\n"
            f"💵 Monto: ${format_amount_es(amount)}\n"
            "📅 Mes: este mes"
        )
        body = f"{summary}\n\n¿Confirmas?"
        options = ["✅ Confirmar", "❌ Cancelar"]
        msg = button_reply_message(number, options, body, "⚙️ Admin Gastos Compartidos ⚙️", "sed_incconf")
        user_responses.append(msg)
        estado_actual_usuario["estado"] = "esperando_confirmacion_ingreso"

    return user_responses, estado_actual_usuario


def handle_waiting_for_income_start_month(
    number: str, estado_actual_usuario: Dict[str, Any], message_id: str, text: str
) -> Tuple[List[str], Dict[str, Any]]:
    """Parse MM/AAAA start month for recurring income, then show confirmation."""
    user_responses = []
    try:
        year, month = _parse_month_year(text)
    except ValueError:
        user_responses.append(
            text_message(number, "❌ No pude entender el mes. Escribí en formato MM/AAAA, ej: 06/2026")
        )
        return user_responses, estado_actual_usuario

    estado_actual_usuario["expense_data"]["income_start_year"] = year
    estado_actual_usuario["expense_data"]["income_start_month"] = month

    amount = estado_actual_usuario["expense_data"].get("income_amount", 0)
    label = estado_actual_usuario["expense_data"].get("income_label", "")
    summary = (
        "🔁 *Ingreso recurrente a registrar:*\n"
        f"🏷️ Descripción: {label}\n"
        f"💵 Monto: ${format_amount_es(amount)}\n"
        f"📅 Desde: {month_name_es(month)} {year}"
    )
    body = f"{summary}\n\n¿Confirmas?"
    options = ["✅ Confirmar", "❌ Cancelar"]
    msg = button_reply_message(number, options, body, "⚙️ Admin Gastos Compartidos ⚙️", "sed_incconf")
    user_responses.append(msg)
    estado_actual_usuario["estado"] = "esperando_confirmacion_ingreso"
    return user_responses, estado_actual_usuario


def handle_income_confirmation(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    number: str,
    estado_actual_usuario: Dict[str, Any],
    text: str,
    interactive_id: Optional[str],
    member_service: MemberService,
    service: Optional[ExpenseService],
    income_repo: "IncomeRepository",
) -> Tuple[List[str], Dict[str, Any]]:
    """Save or cancel the income entry."""
    user_responses = []
    confirmed = interactive_id == "sed_incconf_btn_1" or "confirmar" in text.lower()

    if confirmed and service is not None:
        expense_data = estado_actual_usuario["expense_data"]
        member = member_service.get_member_by_phone(number)
        if member is None:
            user_responses.append(text_message(number, "❌ No se pudo identificar al miembro. Intentá de nuevo."))
            return user_responses, estado_actual_usuario
        try:
            income_type = expense_data.get("income_type", "variable")
            if income_type == "recurring":
                start_year = expense_data["income_start_year"]
                start_month = expense_data["income_start_month"]
                template = income_repo.create_recurring(
                    owner_member_id=member.id,
                    personal_group_id=service.group_id,
                    label=expense_data.get("income_label", ""),
                    amount=float(expense_data.get("income_amount", 0)),
                    start_year=start_year,
                    start_month=start_month,
                )
                income_repo.upsert_recurring_instance(
                    personal_group_id=service.group_id,
                    owner_member_id=member.id,
                    year=start_year,
                    month=start_month,
                    recurring_income_id=template.id,
                    label=template.label,
                    amount=template.amount,
                )
            else:
                today = today_in_buenos_aires()
                income_repo.create_variable_instance(
                    personal_group_id=service.group_id,
                    owner_member_id=member.id,
                    year=today.year,
                    month=today.month,
                    income_date=today,
                    label=expense_data.get("income_label", ""),
                    amount=float(expense_data.get("income_amount", 0)),
                )
            clean_estado_usuario(estado_actual_usuario)
            body = "✨ ¡Ingreso registrado exitosamente!\n\n¿Deseas realizar otra operación?"
        except Exception as exc:  # pylint: disable=broad-except
            print(f"Error creating income: {exc}")
            body = "❌ Ocurrió un error al guardar el ingreso. Intentá de nuevo."
            clean_estado_usuario(estado_actual_usuario)
    else:
        clean_estado_usuario(estado_actual_usuario)
        body = "Operación cancelada. ¿Deseas realizar otra operación?"

    options = ["🏠 Ir al Inicio", "👋 No gracias"]
    user_responses.append(button_reply_message(number, options, body, "⚙️ Admin Gastos Compartidos ⚙️", "sed1"))
    return user_responses, estado_actual_usuario
