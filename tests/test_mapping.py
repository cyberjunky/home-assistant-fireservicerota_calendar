"""Tests for how event titles become availability."""

from __future__ import annotations

import pytest
from aiofireservicerota import AvailabilityCode

from custom_components.fireservicerota_calendar.mapping import event_to_change

from .conftest import VAKANTIE, at

WERK = AvailabilityCode(id=6, name="Werk", short_code="WK", available_for_crewing=None)
CODES = [VAKANTIE, WERK]


@pytest.mark.parametrize(
    ("title", "default", "available", "code", "comments"),
    [
        ("Niet beschikbaar", True, False, None, None),
        ("niet BESCHIKBAAR", True, False, None, None),
        ("Unavailable", True, False, None, None),
        ("Beschikbaar", False, True, None, None),
        ("Available", False, True, None, None),
        ("Tandarts", False, False, None, "Tandarts"),
        ("Tandarts", True, True, None, "Tandarts"),
        # The code decides when it says so, else the default
        ("Vakantie", True, False, 5, None),
        ("Werk", True, True, 6, None),
        ("Niet beschikbaar - werk", True, False, 6, None),
        ("WK late dienst", True, True, 6, "WK late dienst"),
        # A word only matches as a whole word
        ("Werkoverleg", True, True, None, "Werkoverleg"),
        ("", False, False, None, None),
    ],
)
def test_titles(title, default, available, code, comments) -> None:
    change = event_to_change(at(14, 18), at(14, 23), title, None, CODES, default)
    assert (change.available, change.availability_code_id, change.comments) == (
        available,
        code,
        comments,
    )


def test_description_is_the_comment() -> None:
    change = event_to_change(at(14, 18), at(14, 23), "Tandarts", " Afspraak ", CODES, False)
    assert change.comments == "Afspraak"


def test_key_changes_with_the_event() -> None:
    first = event_to_change(at(14, 18), at(14, 23), "Tandarts", None, CODES, False)
    same = event_to_change(at(14, 18), at(14, 23), "Tandarts", None, CODES, False)
    moved = event_to_change(at(14, 19), at(14, 23), "Tandarts", None, CODES, False)
    assert first.key == same.key != moved.key
