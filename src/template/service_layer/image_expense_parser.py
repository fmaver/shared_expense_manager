"""Gemini Vision-based parser for expense images (receipts, payment screenshots)."""

import base64
import json
import logging
import os
import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Dict, List, Optional, cast

from google import genai
from google.genai import types

logger = logging.getLogger(__name__)

# Verify this model ID at https://ai.google.dev/gemini-api/docs/models before deployment
GEMINI_MODEL = "gemini-2.5-flash-lite"
# Backup reader for when Gemini is at capacity. Reuses the key the WhatsApp text parser
# already uses, so no new configuration is needed in Render. Haiku is chosen for cost: this
# only runs during a Gemini outage, and reading a receipt is a narrow extraction task.
CLAUDE_IMAGE_MODEL = "claude-haiku-4-5"
# Claude accepts only these four. Gemini is more permissive — an iPhone photo can arrive as
# image/heic — so a fallback is not always possible, and saying so beats sending a type the
# API will reject.
CLAUDE_SUPPORTED_MEDIA_TYPES = ("image/jpeg", "image/png", "image/gif", "image/webp")


@dataclass
class ParsedImageExpense:  # pylint: disable=too-many-instance-attributes
    amount: Optional[float]
    description: str
    category: str
    expense_date: date
    payment_type: str  # "debit" | "credit"
    confidence: str = field(default="low")  # "high" | "low"
    installments: int = field(default=1)  # number of cuotas; 1 = single payment
    currency: str = field(default="ARS")  # "ARS" or "USD"


class NoExpenseInImage(ValueError):
    """The model did read the image, and it shows no payment or purchase at all.

    Different from None (outage, a reply that can't be parsed, a receipt whose amount is not
    legible): there, the image may still be worth keeping.
    """


def _build_prompt(categories: List[str], today: date) -> str:
    category_list = ", ".join(categories)
    return f"""You are parsing an expense from a WhatsApp image. The image may be:
- A supermarket or store receipt
- A restaurant bill
- A bank payment notification screenshot (e.g. Mercado Pago, Santander, Galicia, BBVA, Naranja, MODO)
- A purchase confirmation screenshot

Today is {today.isoformat()}. Currency is Argentine Pesos (ARS).

Extract these fields:
- shows_expense: false ONLY when the image clearly has nothing to do with a payment, purchase, bill or
  receipt (e.g. a home screen, a chat, a photo, a map). true for any receipt or payment, even a blurry,
  cropped or incomplete one, and whenever you are in doubt. When false, amount is null.
- amount: the total amount paid (float). Look for "Total", "TOTAL", "Monto", "Importe". Required.
  In "3x $ 51.000,50" or "3 cuotas de $ 51.000,50" the figure is ONE installment, not the total.
- amount_text: that same total copied EXACTLY as printed, character by character, keeping every
  "." and "," (e.g. "$ 2.282.578,45"). Argentine receipts use "." for thousands and "," for decimals.
  null when the image prints only the amount of each installment and no total.
- installment_amount_text: the amount of ONE installment copied EXACTLY as printed, including the
  count if it is next to it (e.g. "3x $ 51.000,50"), or null if the image shows no installment amount.
- description: the REAL merchant or payee name, max 4 words, in Spanish as printed on the image —
  never translate it to English (e.g. "Pago tarjeta Santander", not "Santander Credit Card Payment").
  Strip payment-platform prefixes/noise and surface the underlying merchant. Examples:
    "MercPago*Shell" or "MP*Shell" → "Shell" (category: transporte)
    "MercPago*Netflix" → "Netflix" (category: entretenimiento)
    "MercPago*McDonalds" → "McDonald's" (category: comida)
    Transfer to a person or store via Mercado Pago → use the person/store name, not "Mercado Pago"
    CVU/alias transfers → use the recognizable destination name if possible
  General rule: strip payment platform prefixes (MercPago*, MP*) to find the real merchant or payee,
  then use that name to improve category inference too.
- date: transaction date in YYYY-MM-DD format. Use today ({today.isoformat()}) if not visible.
  Argentine dates are printed day first, DD/MM/YY or DD/MM/YYYY: "12/11/26" is 12 November 2026.
- date_text: the transaction date copied EXACTLY as printed (e.g. "12/11/26"), or null if none.
- category: one of {category_list}
- payment_type: "credit" if the image shows installments (cuotas) or a purchase charged to a credit card;
  "debit" otherwise. Paying a credit card statement ("Pago de tarjeta", debited from an account) is
  "debit" with installments 1 — the money leaves the account now.
- installments: integer number of cuotas shown in the image (e.g. "9 cuotas sin interés" → 9,
  "en 3 cuotas" → 3, "3x $ 51.000,50" → 3). Default 1 if no installments are shown or payment_type is "debit".
- confidence: "high" if amount and merchant are clearly visible; "low" if you guessed any key field
- currency: "USD" if the receipt/screenshot clearly shows amounts in US dollars; "ARS" otherwise (default)

Respond ONLY with a JSON object, no markdown fences, no explanation:
{{
  "shows_expense": <true or false>,
  "amount": <number or null>,
  "amount_text": "<string or null>",
  "installment_amount_text": "<string or null>",
  "description": "<string>",
  "date": "<YYYY-MM-DD>",
  "date_text": "<string or null>",
  "category": "<category>",
  "payment_type": "debit" or "credit",
  "installments": <integer>,
  "confidence": "high" or "low",
  "currency": "ARS" or "USD"
}}"""


# Gemini answers 503 UNAVAILABLE when the model is busy, and 429 when quota is exhausted.
# google-genai raises these as plain exceptions rather than typed ones, so detection is on the
# message. Kept deliberately narrow: only capacity, never "this image is unreadable".
_CAPACITY_MARKERS = ("503", "unavailable", "overloaded", "high demand", "429", "resource_exhausted")


def _is_capacity_error(exc: Exception) -> bool:
    """True when the provider was too busy, as opposed to the request being wrong."""
    message = str(exc).lower()
    return any(marker in message for marker in _CAPACITY_MARKERS)


def parse_image_expense(
    image_bytes: bytes,
    mime_type: str,
    categories: List[str],
    today: Optional[date] = None,
) -> Optional[ParsedImageExpense]:
    """Parse expense details from an image, with Claude as a backup for Gemini outages.

    Gemini is tried first. If it answers 503/429 — a transient capacity problem rather than
    anything wrong with the picture — the same image is retried on Claude. Every other
    outcome is taken at face value: a missing key, an unreadable image or "no amount here"
    are answers, and paying a second model to reach the same one would be waste.

    Returns None when neither model could read an expense. The only exception it raises is
    `NoExpenseInImage`, when a model answered that there is no expense to read.
    """
    if today is None:
        today = date.today()

    try:
        return _parse_with_gemini(image_bytes, mime_type, categories, today)
    except NoExpenseInImage:
        raise
    except Exception as exc:  # pylint: disable=broad-except
        if not _is_capacity_error(exc):
            logger.warning("Image expense parsing failed: %s", exc)
            return None
        logger.warning("Gemini unavailable (%s) — retrying this image on Claude", exc)

    try:
        return _parse_with_claude(image_bytes, mime_type, categories, today)
    except NoExpenseInImage:
        raise
    except Exception as exc:  # pylint: disable=broad-except
        logger.warning("Claude image fallback also failed: %s", exc)
        return None


def _parse_with_gemini(
    image_bytes: bytes,
    mime_type: str,
    categories: List[str],
    today: date,
) -> Optional[ParsedImageExpense]:
    """Read the image with Gemini Vision.

    Deliberately does not catch: the caller decides whether a failure is a capacity blip worth
    retrying on another model, or a real problem with the image.
    """
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        logger.warning("GEMINI_API_KEY not set — image expense parsing disabled")
        return None

    client = genai.Client(api_key=api_key)
    response = client.models.generate_content(
        model=GEMINI_MODEL,
        contents=[
            types.Part.from_bytes(data=image_bytes, mime_type=mime_type),
            types.Part.from_text(text=_build_prompt(categories, today)),
        ],
        # Extraction, not writing: the same screenshot must give the same expense every time.
        config=types.GenerateContentConfig(temperature=0),
    )

    return _to_parsed_expense(response.text.strip() if response.text else "", categories, today)


def _parse_with_claude(
    image_bytes: bytes,
    mime_type: str,
    categories: List[str],
    today: date,
) -> Optional[ParsedImageExpense]:
    """Read the image with Claude when Gemini is unavailable.

    Reuses ANTHROPIC_API_KEY, already configured for the WhatsApp text parser, and the same
    prompt as Gemini so both models are answering exactly the same question.
    """
    api_key = os.getenv("ANTHROPIC_API_KEY")
    if not api_key:
        logger.warning("ANTHROPIC_API_KEY not set — no fallback available for image parsing")
        return None

    if mime_type not in CLAUDE_SUPPORTED_MEDIA_TYPES:
        logger.warning("Cannot retry a %s image on Claude — unsupported media type", mime_type)
        return None

    import anthropic  # pylint: disable=import-outside-toplevel

    client = anthropic.Anthropic(api_key=api_key)
    response = client.messages.create(
        model=CLAUDE_IMAGE_MODEL,
        max_tokens=1024,
        messages=[
            {
                "role": "user",
                "content": [
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            # Narrowed above, so this is one of the four Claude accepts.
                            "media_type": cast(Any, mime_type),
                            "data": base64.standard_b64encode(image_bytes).decode("utf-8"),
                        },
                    },
                    {"type": "text", "text": _build_prompt(categories, today)},
                ],
            }
        ],
    )

    raw = response.content[0].text.strip()  # type: ignore[union-attr]
    return _to_parsed_expense(raw, categories, today)


def _to_parsed_expense(raw: str, categories: List[str], today: date) -> Optional[ParsedImageExpense]:
    """Turn a model's JSON reply into a ParsedImageExpense.

    Shared by both providers so a screenshot cannot be interpreted differently depending on
    which model happened to be available.
    """
    if raw.startswith("```"):
        raw = "\n".join(line for line in raw.splitlines() if not line.startswith("```")).strip()
    if not raw:
        logger.warning("Image parsing: empty response from the model")
        return None

    data: Dict[str, Any] = json.loads(raw)

    amount, installments = _purchase_total(data)
    if amount is None:
        logger.info("Image parsing: amount not found in image")
        if data.get("shows_expense") is False:
            raise NoExpenseInImage("Could not read an expense from that image")
        return None

    expense_date = parse_date_text(data.get("date_text"), today) or _model_date(data.get("date"), today)

    category = str(data.get("category", "otros"))
    if category not in categories:
        category = "otros"

    return ParsedImageExpense(
        amount=amount,
        description=str(data.get("description", "Gasto")).strip() or "Gasto",
        category=category,
        expense_date=expense_date,
        payment_type="credit" if installments > 1 else str(data.get("payment_type", "debit")),
        confidence=str(data.get("confidence", "low")),
        installments=installments,
        currency=str(data.get("currency", "ARS")),
    )


# "3x $ 1.000", "Visa 3 x 1.000", "en 3 cuotas de $ 1.000": the count, then each installment.
_COUNT_BEFORE = re.compile(r"(?<![\d.,])(\d{1,2})\s*(?:x|×|cuotas?\b[^\d$]*)(?=\D*\d)", re.IGNORECASE)
# "$ 1.000 x 3": the same thing, the other way round.
_COUNT_AFTER = re.compile(r"\s*(?:x|×)\s*(\d{1,2})(?:\s*cuotas?)?\s*$", re.IGNORECASE)
# "$ 3.000 en 3 cuotas": here the figure is the total, so the count is only dropped.
_TOTAL_IN_INSTALLMENTS = re.compile(r"\s*\ben\s+\d{1,2}\s*cuotas?\b\D*$", re.IGNORECASE)


def _split_installment_count(text: Any) -> tuple[Optional[int], Any]:
    """Separate the count from "3x $ 1.000"; without the split its digits would join the amount."""
    if not isinstance(text, str):
        return None, text
    after = _COUNT_AFTER.search(text)
    if after and any(ch.isdigit() for ch in text[slice(after.start())]):
        return int(after.group(1)), _COUNT_AFTER.sub("", text)
    before = _COUNT_BEFORE.search(text)
    if before:
        end = before.end()
        return int(before.group(1)), text[end:]
    return None, _TOTAL_IN_INSTALLMENTS.sub("", text)


def _purchase_total(data: Dict[str, Any]) -> tuple[Optional[float], int]:
    """The whole purchase and its number of installments.

    Many confirmations print only "3x $ 1.000". An expense stores the whole purchase and splits it
    into installments itself, so the installment has to be multiplied back. A total that is printed
    on its own wins over the product.
    """
    total_count, total_text = _split_installment_count(data.get("amount_text"))
    each_count, each_text = _split_installment_count(data.get("installment_amount_text"))
    installments = max(1, total_count or each_count or int(data.get("installments") or 1))

    total = parse_amount_text(total_text)
    each = total if total_count else parse_amount_text(each_text)
    if each is not None and installments > 1 and (total is None or total == each):
        return round(each * installments, 2), installments
    if total is None and data.get("amount") is not None:
        total = float(data["amount"])
    return total if total is not None else each, installments


_AMOUNT_CHARS = re.compile(r"[^0-9.,]")
_ISO_DATE = re.compile(r"(\d{4})-(\d{1,2})-(\d{1,2})")
_DAY_FIRST_DATE = re.compile(r"(\d{1,2})[/.-](\d{1,2})[/.-](\d{2,4})")


def parse_amount_text(text: Any) -> Optional[float]:
    """Read an amount as printed: "2.282.578,45" (Argentina) or "1,234.56" (US).

    The separator that appears last is the decimal one when both are present. With only one
    kind, it is a decimal separator when followed by one or two digits, and a thousands
    separator otherwise ("1.500" is fifteen hundred, "12.5" is twelve and a half).
    """
    if not isinstance(text, str):
        return None
    cleaned = _AMOUNT_CHARS.sub("", text)
    if not any(ch.isdigit() for ch in cleaned):
        return None
    if "." in cleaned and "," in cleaned:
        decimal = "." if cleaned.rfind(".") > cleaned.rfind(",") else ","
        thousands = "," if decimal == "." else "."
        normalised = cleaned.replace(thousands, "").replace(decimal, ".")
    elif "." in cleaned or "," in cleaned:
        sep = "." if "." in cleaned else ","
        parts = cleaned.split(sep)
        if len(parts) == 2 and len(parts[1]) in (1, 2):
            normalised = parts[0] + "." + parts[1]
        else:
            normalised = "".join(parts)
    else:
        normalised = cleaned
    try:
        return float(normalised)
    except ValueError:
        return None


def parse_date_text(text: Any, today: date) -> Optional[date]:
    """Read a printed date, day first ("12/11/26" is 12 November 2026). Future dates are rejected."""
    if not isinstance(text, str):
        return None
    try:
        iso = _ISO_DATE.search(text)
        if iso:
            parsed = date(int(iso.group(1)), int(iso.group(2)), int(iso.group(3)))
        else:
            match = _DAY_FIRST_DATE.search(text)
            if not match:
                return None
            year = int(match.group(3))
            if year < 100:
                year += 2000
            parsed = date(year, int(match.group(2)), int(match.group(1)))
    except ValueError:
        return None
    return parsed if parsed <= today else None


def _model_date(value: Any, today: date) -> date:
    """The model's own ISO date, or today when it is missing, invalid or in the future."""
    if not value:
        return today
    try:
        parsed = date.fromisoformat(str(value))
    except ValueError:
        return today
    return parsed if parsed <= today else today
