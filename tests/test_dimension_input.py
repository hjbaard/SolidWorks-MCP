"""Integration tests: SolidWorks' "input dimension value" option is off while a
tool call runs, so no new dimension waits on its popup, and back to what it was
afterwards, so a person working in the same SolidWorks keeps their setting.

The `sw` fixture keeps the option off for the whole run, since the other tests
call tools directly; these tests switch it on first and put the fixture's value
back at the end.

Marked `solidworks` -- they need a running SolidWorks (auto-skipped otherwise).
"""

import pytest

from solidworks_mcp.constants import SW_TOGGLE_INPUT_DIM_VAL_ON_CREATE
from solidworks_mcp.errors import SolidWorksError

pytestmark = pytest.mark.solidworks


def _dimension_input(session):
    return bool(session._sw.GetUserPreferenceToggle(SW_TOGGLE_INPUT_DIM_VAL_ON_CREATE))


def _set_dimension_input(session, value):
    session._sw.SetUserPreferenceToggle(SW_TOGGLE_INPUT_DIM_VAL_ON_CREATE, value)


def test_a_dimensioning_call_runs_with_the_option_off_and_gives_it_back(part):
    fixture_value = _dimension_input(part)
    seen = []

    def build():
        seen.append(_dimension_input(part))
        # fail here rather than leave the next dimension waiting on the popup
        assert seen == [False], "a dimension made during the call would wait on the popup"
        return part.add_box(40, 20, 10)  # a fully dimensioned sketch

    _set_dimension_input(part, True)
    try:
        made = part.run_guarded(build)
        after = _dimension_input(part)
    finally:
        _set_dimension_input(part, fixture_value)

    assert seen == [False], "a dimension made during the call would wait on the popup"
    assert after is True, "the person's setting did not come back"
    assert made["mass_properties"]["volume_mm3"] == pytest.approx(8000)


def test_a_refused_call_gives_the_option_back_too(part):
    fixture_value = _dimension_input(part)
    part.add_box(40, 20, 10)
    def cut_beside():
        assert not _dimension_input(part), "a dimension made during the call would wait on the popup"
        # drawn beside the block: refused only once its sketch is complete
        return part.cut_profile([[100, 100], [110, 100], [110, 110], [100, 110]], 2)

    _set_dimension_input(part, True)
    try:
        with pytest.raises(SolidWorksError):
            part.run_guarded(cut_beside)
        after = _dimension_input(part)
    finally:
        _set_dimension_input(part, fixture_value)

    assert after is True


def test_an_option_left_off_stays_off(part):
    fixture_value = _dimension_input(part)
    _set_dimension_input(part, False)
    try:
        part.run_guarded(part.add_box, 40, 20, 10)
        after = _dimension_input(part)
    finally:
        _set_dimension_input(part, fixture_value)

    assert after is False
