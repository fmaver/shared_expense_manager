"""The category for a typed description: one from the list, or nothing."""

from unittest.mock import patch

import pytest

from template.service_layer.category_suggester import suggest_category

CLIENT = "template.service_layer.category_suggester.genai.Client"
CATEGORIES = ["comida", "salud", "otros"]


@pytest.mark.parametrize(
    "reply, expected",
    [
        ('{"category": "salud"}', "salud"),
        ('{"category": null}', None),
        ('{"category": "farmacia"}', None),  # not one of ours
        ('{"category": ["salud"]}', None),
        ('["salud"]', None),
        ("salud", None),
        ("", None),
        (None, None),
    ],
)
def test_only_a_known_category_counts(monkeypatch, reply, expected):
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    with patch(CLIENT) as client:
        client.return_value.models.generate_content.return_value.text = reply
        assert suggest_category("Farmacia", CATEGORIES) == expected


def test_an_outage_is_not_an_error(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    with patch(CLIENT) as client:
        client.return_value.models.generate_content.side_effect = TimeoutError("slow")
        assert suggest_category("Farmacia", CATEGORIES) is None


def test_without_a_key_nobody_is_asked(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with patch(CLIENT) as client:
        assert suggest_category("Farmacia", CATEGORIES) is None
    client.assert_not_called()
