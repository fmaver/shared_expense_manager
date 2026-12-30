"""Quick capture: a screenshot from the iOS shortcut becomes a draft, and the person decides.

Nothing is created without an explicit choice. A capture only stores a draft (with its image)
and answers with a summary and a menu; the expense exists once the person taps a group. An
image that cannot be read is kept as a pending draft too, so nothing taken from the phone is
lost; only a picture the reader says has no expense at all (an accidental tap) is discarded.

**Confirm creates exactly one expense, even when called twice at once** (double tap, network
retry). The draft row is locked with ``SELECT ... FOR UPDATE`` and its status is checked inside
that transaction. The existing creation path commits internally (once per month it touches, to
release the month's lock), and that first commit would also release the draft's lock. So the
draft is marked ``confirmed`` and flushed *before* creating the expense: the first internal
commit persists the expense rows and the draft's new status together, and a confirm waiting on
the lock then sees ``confirmed`` and answers 409. When creation is refused before any commit
(a settled month, a credit expense in a one-time group) the transaction is rolled back and the
draft is back to ``pending`` with its image.
"""

import logging
from datetime import date, datetime, timedelta
from typing import Optional

from fastapi import BackgroundTasks, HTTPException, status
from sqlalchemy.orm import Session

from template.adapters.orm import ExpenseDraftModel
from template.adapters.repositories import (
    ExpenseDraftRepository,
    GroupRepository,
    MemberRepository,
    SQLAlchemyExpenseRepository,
)
from template.domain.models.category import Category
from template.domain.models.group import GroupType
from template.domain.models.member import Member
from template.domain.schemas.expense import (
    CategorySchema,
    ExpenseCreate,
    ExpenseResponse,
    SplitStrategySchema,
)
from template.domain.schemas.quick_capture import (
    DraftResponse,
    QuickCaptureAction,
    QuickCaptureResult,
)
from template.service_layer.category_suggester import suggest_category
from template.service_layer.expense_creation import create_expense_with_effects
from template.service_layer.expense_draft_service import (
    build_expense_draft,
    normalise_mime,
    validate_image,
)
from template.service_layer.expense_service import ExpenseService
from template.service_layer.group_service import GroupService
from template.service_layer.image_expense_parser import NoExpenseInImage
from template.service_layer.member_service import MemberService
from template.service_layer.push_service import PushService
from template.service_layer.quick_capture_text import (
    GroupCandidate,
    money_text,
    option_labels,
    pending_push_body,
    pick_options,
    similar_warning,
    summary_text,
)

logger = logging.getLogger(__name__)

RANKING_WINDOW_DAYS = 90
PENDING = "pending"
CONFIRMED = "confirmed"
DISCARDED = "discarded"

UNREADABLE_SUMMARY = "Captura sin leer"
NO_EXPENSE_SUMMARY = "Sin gasto"
NO_EXPENSE_MESSAGE = "No vi ningún gasto en la captura. No se guardó nada"
UNREADABLE_MESSAGE = "No pude leerla, quedó en borradores"
KEEP_LABEL = "Editar en la app"
DISCARD_LABEL = "Cancelar"
# The shortcut looks for "Cambiar la descripción" inside the tapped option: don't reword it.
EDIT_LABEL = "✏️ Cambiar la descripción"
KEPT_MESSAGE = "Guardado en borradores"
DISCARDED_MESSAGE = "Descartado"
OPTION_GONE = "Esa opción ya no está disponible. Quedó en borradores"
ALREADY_RESOLVED = "Ese borrador ya se resolvió"
GROUP_UNAVAILABLE = "Ese grupo no está disponible"
NOT_FOUND = "Borrador no encontrado"
NO_AMOUNT = "Ese borrador no tiene monto: completalo en la app"

PUSH_TITLE = "Jirens"
PUSH_URL = "/drafts"
PUSH_TAG = "drafts-pending"


def _normalise_payment_type(value: Optional[str]) -> str:
    return "credit" if (value or "").strip().lower() in ("credit", "credito", "crédito") else "debit"


def _normalise_currency(value: Optional[str]) -> str:
    return "USD" if (value or "").strip().upper() == "USD" else "ARS"


class QuickCaptureService:
    """Use cases behind the shortcut endpoints. Commits its own transactions."""

    def __init__(self, db: Session):
        self._db = db
        self._drafts = ExpenseDraftRepository(db)
        self._groups = GroupRepository(db)
        self._expenses = SQLAlchemyExpenseRepository(db)

    # ------------------------------------------------------------------ capture

    def capture(self, member: Member, image: bytes, mime: str) -> QuickCaptureResult:
        """Store and read a screenshot; answer the summary and the menu. Creates no expense."""
        draft, options = self._store_and_read(member, image, mime, discard_if_no_expense=True)
        if draft.status == DISCARDED:
            return QuickCaptureResult(
                draft_id=draft.id,
                status="no_expense",
                summary=NO_EXPENSE_SUMMARY,
                warning=None,
                actions=[],
                message=NO_EXPENSE_MESSAGE,
            )
        if options is None:
            self.notify_pending(member.id)
            return QuickCaptureResult(
                draft_id=draft.id,
                status="unreadable",
                summary=UNREADABLE_SUMMARY,
                warning=None,
                actions=[],
                message=UNREADABLE_MESSAGE,
            )

        amount = float(draft.amount or 0)
        currency = draft.currency or "ARS"
        actions = [
            QuickCaptureAction(label=label, action="confirm", group_id=c.group_id) for label, c in options.items()
        ]
        group_labels = [a.label for a in actions]
        actions.append(QuickCaptureAction(label=KEEP_LABEL, action="keep"))
        actions.append(QuickCaptureAction(label=DISCARD_LABEL, action="discard"))
        summary = summary_text(
            category=draft.category or "otros",
            description=draft.description or "",
            amount=amount,
            currency=currency,
            payment_type=draft.payment_type or "debit",
            installments=draft.installments or 1,
        )
        warning = self._similar_warning(draft, list(options.values()))
        return QuickCaptureResult(
            draft_id=draft.id,
            status="read",
            summary=summary,
            warning=warning,
            actions=actions,
            description=draft.description or "",
            prompt=f"{summary}\n{warning}" if warning else summary,
            options=[*group_labels, EDIT_LABEL, KEEP_LABEL, DISCARD_LABEL],
            options_after_edit=[*group_labels, KEEP_LABEL, DISCARD_LABEL],
            message=None,
        )

    def _store_and_read(
        self, member: Member, image: bytes, mime: str, discard_if_no_expense: bool = False
    ) -> tuple[ExpenseDraftModel, Optional[dict[str, GroupCandidate]]]:
        """Validate, save the draft with its image, read it and fill it in.

        Returns the draft and its ranked group options by menu label, or None for options when the image
        could not be read (no amount). Shared by the shortcut and the app's "Dejar para después".

        `discard_if_no_expense` is for the shortcut, which a double tap can fire by accident: when
        the reader answers that the picture has no expense, the draft is discarded. If the reader
        failed, or there is an expense it can't make out, the draft always stays.
        """
        mime = normalise_mime(mime)
        try:
            validate_image(image, mime)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

        # Committed before the (slow, fallible) read, so the image survives whatever happens next.
        draft = self._drafts.add(ExpenseDraftModel(member_id=member.id, status=PENDING, image=image, image_mime=mime))
        self._drafts.commit()

        try:
            read = build_expense_draft(image, mime)
        except NoExpenseInImage:
            read = None
            if discard_if_no_expense:
                self.discard(member, draft.id)
                return draft, None
        except ValueError as exc:
            logger.info("Quick capture draft %s unreadable: %s", draft.id, exc)
            read = None
        except Exception:  # pylint: disable=broad-except
            logger.exception("Quick capture draft %s: the image parser failed", draft.id)
            read = None

        if read is None:
            return draft, None

        payment_type = _normalise_payment_type(read.payment_type)
        category = read.category if read.category in Category.get_user_categories() else "otros"
        draft.amount = read.amount
        draft.description = (read.description or "").strip()[:255] or None
        draft.category = category
        draft.expense_date = read.date
        draft.payment_type = payment_type
        draft.installments = max(1, int(read.installments or 1)) if payment_type == "credit" else 1
        draft.currency = _normalise_currency(read.currency)
        draft.confidence = read.confidence

        if read.amount is None:
            self._drafts.commit()
            return draft, None

        candidates = self._candidates(member, category)
        options = pick_options(candidates, payment_type)
        labels = option_labels(candidates, float(read.amount), draft.currency)
        draft.suggested_group_id = options[0].group_id if options else None
        self._drafts.commit()
        return draft, {labels[option.group_id]: option for option in options}

    def _candidates(self, member: Member, category: str) -> list[GroupCandidate]:
        """The member's non-archived groups (personal included), with recent-use counts."""
        # The personal group competes like any other, so make sure it exists.
        GroupService(self._groups).get_or_create_personal_group(member.id)
        since = date.today() - timedelta(days=RANKING_WINDOW_DAYS)
        recent = self._expenses.count_recent_expenses_by_group(member.id, since)
        same_category = self._expenses.count_recent_expenses_by_group(member.id, since, category=category)
        candidates = []
        for group in self._groups.list_for_member(member.id, include_personal=True):
            if group.id is None:
                continue
            candidates.append(
                GroupCandidate(
                    group_id=group.id,
                    name=group.name,
                    group_type=GroupType(group.group_type).value,
                    member_count=len(self._groups.list_members(group.id)),
                    recent_count=recent.get(group.id, 0),
                    category_count=same_category.get(group.id, 0),
                )
            )
        return candidates

    def _similar_warning(self, draft: ExpenseDraftModel, options: list[GroupCandidate]) -> Optional[str]:
        """The first likely duplicate across the offered groups. Informative, never blocking."""
        if draft.amount is None or draft.expense_date is None:
            return None
        for option in options:
            matches = ExpenseService(self._expenses, option.group_id, self._groups).find_similar_expenses(
                draft.expense_date.year,
                draft.expense_date.month,
                draft.amount,
                draft.description or "",
                draft.expense_date,
                draft.currency or "ARS",
            )
            if matches:
                match = matches[0]
                return similar_warning(match.description, match.amount, match.currency or "ARS")
        return None

    # ------------------------------------------------------------------- choose

    def choose(  # pylint: disable=too-many-arguments, too-many-positional-arguments
        self,
        member: Member,
        draft_id: int,
        option: str,
        description: Optional[str],
        background_tasks: BackgroundTasks,
    ) -> str:
        """Run the menu option the person tapped and answer the closing text.

        The new description is saved first, with the category that goes with it, so it survives
        whatever comes next: "Editar en la app", or a group whose month turns out to be settled.
        """
        option = option.strip()
        try:
            if option == DISCARD_LABEL:
                self.discard(member, draft_id)
                return DISCARDED_MESSAGE
            text = " ".join((description or "").split())[:255]
            edited = self._is_new_description(member, draft_id, text)
            category = suggest_category(text, Category.get_user_categories()) if edited else None
            draft = self._describe(member, draft_id, text, category)
            if option == KEEP_LABEL:
                self.keep(member, draft_id)
                return KEPT_MESSAGE
            group_id = self._group_for_label(member, draft, option)
            if group_id is None:
                return OPTION_GONE
            expense = self.confirm(member, draft_id, group_id, background_tasks)
            return self.confirmed_message(expense, group_id, with_category=edited)
        except HTTPException as exc:
            if exc.status_code == status.HTTP_404_NOT_FOUND:
                raise
            return str(exc.detail)

    def _is_new_description(self, member: Member, draft_id: int, text: str) -> bool:
        """Whether the person rewrote a draft that is still pending. Leaves no transaction open:
        what follows is a call to the model."""
        draft = self._drafts.get_owned(draft_id, member.id)
        edited = draft is not None and draft.status == PENDING and text not in ("", draft.description)
        self._db.rollback()
        return edited

    def _describe(self, member: Member, draft_id: int, text: str, category: Optional[str]) -> ExpenseDraftModel:
        """Save the description the person typed and its category; without one, what was read stays."""
        draft = self._drafts.get_owned_for_update(draft_id, member.id)
        if draft is None:
            self._db.rollback()
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)
        if draft.status != PENDING:
            self._db.rollback()
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=ALREADY_RESOLVED)
        if text:
            draft.description = text
        if category:
            draft.category = category
        self._drafts.commit()
        return draft

    def _group_for_label(self, member: Member, draft: ExpenseDraftModel, label: str) -> Optional[int]:
        """The group behind a menu label, or None when no group reads like that any more."""
        labels = option_labels(
            self._candidates(member, draft.category or "otros"), float(draft.amount or 0), draft.currency or "ARS"
        )
        return next((group_id for group_id, text in labels.items() if text == label), None)

    # ------------------------------------------------------------------ confirm

    def confirm(
        self, member: Member, draft_id: int, group_id: int, background_tasks: BackgroundTasks
    ) -> ExpenseResponse:
        """Turn a pending draft into an expense in `group_id`, through the normal creation path."""
        draft = self._drafts.get_owned_for_update(draft_id, member.id)
        if draft is None:
            self._db.rollback()
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)
        if draft.status != PENDING:
            self._db.rollback()
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=ALREADY_RESOLVED)
        if draft.amount is None:
            self._db.rollback()
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=NO_AMOUNT)
        available = {g.id for g in self._groups.list_for_member(member.id, include_personal=True)}
        if group_id not in available:
            self._db.rollback()
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=GROUP_UNAVAILABLE)

        try:
            expense_data = ExpenseCreate(
                description=draft.description or "Gasto",
                amount=draft.amount,
                date=draft.expense_date or date.today(),
                category=CategorySchema(name=draft.category or "otros"),
                payer_id=member.id,
                payment_type=_normalise_payment_type(draft.payment_type),
                installments=draft.installments or 1,
                split_strategy=SplitStrategySchema(type="equal"),
                currency=_normalise_currency(draft.currency),
            )
        except ValueError as exc:
            self._db.rollback()
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

        # Marked before creating: the creation path's first commit persists this together with
        # the expense rows (see the module docstring for why).
        draft.status = CONFIRMED
        draft.resolved_at = datetime.utcnow()
        self._db.flush()

        group_service = GroupService(self._groups)
        try:
            response = create_expense_with_effects(
                service=ExpenseService(self._expenses, group_id=group_id, group_repo=self._groups),
                expense_data=expense_data,
                creator=member,
                background_tasks=background_tasks,
                member_service=MemberService(MemberRepository(self._db)),
                group_service=group_service,
                repository=self._expenses,
                db=self._db,
            )
        except ValueError as exc:
            self._db.rollback()
            code = status.HTTP_409_CONFLICT if "está saldado" in str(exc) else status.HTTP_400_BAD_REQUEST
            raise HTTPException(status_code=code, detail=str(exc)) from exc

        draft.expense_id = response.id
        draft.image = None
        draft.image_mime = None
        self._drafts.commit()
        return response

    def confirmed_message(self, expense: ExpenseResponse, group_id: int, with_category: bool = False) -> str:
        """Closing notification text: "Gasto creado · $5.000 · Fran y Guada".

        `with_category` adds it ("💊 Salud") when it was chosen after the menu was shown.
        """
        group = self._groups.get(group_id)
        if group is None or group.group_type == GroupType.PERSONAL:
            name = "Personal"
        else:
            name = group.name
        parts = ["Gasto creado", money_text(expense.amount, expense.currency or "ARS")]
        if with_category:
            parts.append(f"{Category.get_category_emoji(expense.category)} {expense.category.capitalize()}".strip())
        return " · ".join([*parts, name])

    # ------------------------------------------------------------ keep/discard

    def keep(self, member: Member, draft_id: int) -> None:
        """Leave the draft pending for the app, and remind through push."""
        draft = self._drafts.get_owned(draft_id, member.id)
        if draft is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)
        if draft.status != PENDING:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=ALREADY_RESOLVED)
        self.notify_pending(member.id)

    def discard(self, member: Member, draft_id: int) -> None:
        """Drop a pending draft and its image. Discarding twice is a no-op."""
        draft = self._drafts.get_owned_for_update(draft_id, member.id)
        if draft is None:
            self._db.rollback()
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)
        if draft.status == DISCARDED:
            self._db.rollback()
            return
        if draft.status != PENDING:
            self._db.rollback()
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=ALREADY_RESOLVED)
        draft.status = DISCARDED
        draft.image = None
        draft.image_mime = None
        draft.resolved_at = datetime.utcnow()
        self._drafts.commit()

    # ------------------------------------------------------------- app drafts

    def save_for_later(self, member: Member, image: bytes, mime: str) -> DraftResponse:
        """ "Dejar para después" from the app: store and read, no push (the person is in the app)."""
        draft, _ = self._store_and_read(member, image, mime)
        return self._draft_response(draft, self._group_names([draft]))

    def list_pending_responses(self, member: Member) -> list[DraftResponse]:
        """The member's pending drafts, oldest first."""
        drafts = self._drafts.list_pending(member.id)
        names = self._group_names(drafts)
        return [self._draft_response(d, names) for d in drafts]

    def get_image(self, member: Member, draft_id: int) -> tuple[bytes, str]:
        """The draft's image and mime; 404 when not the member's or already cleared."""
        draft = self._drafts.get_owned(draft_id, member.id)
        if draft is None or not draft.image:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)
        return bytes(draft.image), draft.image_mime or "application/octet-stream"

    def resolve(self, member: Member, draft_id: int) -> None:
        """The app saved the expense with its own form: close the draft and drop the image."""
        draft = self._drafts.get_owned_for_update(draft_id, member.id)
        if draft is None:
            self._db.rollback()
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)
        if draft.status != PENDING:
            self._db.rollback()
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=ALREADY_RESOLVED)
        draft.status = CONFIRMED
        draft.image = None
        draft.image_mime = None
        draft.resolved_at = datetime.utcnow()
        self._drafts.commit()

    def _group_names(self, drafts: list[ExpenseDraftModel]) -> dict[int, str]:
        names: dict[int, str] = {}
        for group_id in {d.suggested_group_id for d in drafts if d.suggested_group_id is not None}:
            group = self._groups.get(group_id)
            if group is not None:
                names[group_id] = "Personal" if group.group_type == GroupType.PERSONAL else group.name
        return names

    @staticmethod
    def _draft_response(draft: ExpenseDraftModel, names: dict[int, str]) -> DraftResponse:
        return DraftResponse(
            id=draft.id,
            amount=draft.amount,
            description=draft.description,
            category=draft.category,
            date=draft.expense_date,
            payment_type=draft.payment_type,
            installments=draft.installments,
            currency=draft.currency,
            confidence=draft.confidence,
            suggested_group_id=draft.suggested_group_id,
            suggested_group_name=names.get(draft.suggested_group_id) if draft.suggested_group_id else None,
            has_image=draft.has_image,
            created_at=draft.created_at,
        )

    # -------------------------------------------------------------------- push

    def notify_pending(self, member_id: int) -> None:
        """Push (only push, no mail) the list of pending drafts, replacing the previous one."""
        drafts = self._drafts.list_pending(member_id)
        if not drafts:
            return
        body = pending_push_body([(d.description or "", d.amount, d.currency or "ARS") for d in drafts])
        PushService(self._db).send_if_subscribed(member_id, PUSH_TITLE, body, PUSH_URL, tag=PUSH_TAG)
