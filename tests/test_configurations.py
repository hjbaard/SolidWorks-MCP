"""Integration tests for configurations, component suppression per
configuration, and the read-only refusal.

Marked `solidworks` -- they need a running SolidWorks (auto-skipped otherwise).
"""

import os
import stat

import pytest

from solidworks_mcp.errors import SolidWorksError

pytestmark = pytest.mark.solidworks


def names(session):
    return [c["name"] for c in session.list_configurations()["configurations"]]


def test_a_new_part_has_one_active_configuration(part):
    listed = part.list_configurations()
    assert listed["count"] == 1 and listed["configurations"][0]["active"] is True
    assert listed["read_only"] is False


def test_a_configuration_is_added_activated_and_deleted(part):
    part.add_box(40, 20, 10)
    first = part.list_configurations()["active"]
    added = part.add_configuration("Long", description="the long one")
    assert added["active"] == "Long" and names(part) == [first, "Long"]
    assert part.list_configurations()["configurations"][1]["description"] == "the long one"
    assert part.activate_configuration(first)["active"] == first
    deleted = part.delete_configuration("long")  # any case
    assert deleted["deleted"] == "Long" and names(part) == [first]


def test_add_configuration_can_keep_the_active_one(part):
    first = part.list_configurations()["active"]
    added = part.add_configuration("Spare", activate=False)
    assert added["active"] == first


def test_a_derived_configuration_names_its_parent(part):
    first = part.list_configurations()["active"]
    part.add_configuration("Child", parent=first)
    child = next(c for c in part.list_configurations()["configurations"] if c["name"] == "Child")
    assert child["parent"] == first


def test_the_active_configuration_cannot_be_deleted(part):
    part.add_configuration("Other")
    with pytest.raises(SolidWorksError, match="is the active configuration"):
        part.delete_configuration("Other")


def test_the_only_configuration_cannot_be_deleted(part):
    only_one = part.list_configurations()["active"]
    with pytest.raises(SolidWorksError, match="only configuration"):
        part.delete_configuration(only_one)


def test_an_unknown_configuration_lists_the_ones_there_are(part):
    first = part.list_configurations()["active"]
    with pytest.raises(SolidWorksError, match=first):
        part.activate_configuration("Nope")


def test_a_duplicate_configuration_is_refused(part):
    part.add_configuration("Twice")
    with pytest.raises(SolidWorksError, match="exists already"):
        part.add_configuration("twice")


def test_a_read_only_file_refuses_configuration_changes_with_the_reason(sw, tmp_path):
    # the case of a part checked in to a vault: SolidWorks silently ignores the delete
    sw.new_part()
    sw.add_box(40, 20, 10)
    sw.add_configuration("Second", activate=False)
    path = sw.save_part(str(tmp_path / "locked.sldprt"))["path"]
    sw.close_part()
    os.chmod(path, stat.S_IREAD)
    try:
        sw.open_part(path)
        assert sw.list_configurations()["read_only"] is True
        with pytest.raises(SolidWorksError, match="read-only"):
            sw.delete_configuration("Second")
        with pytest.raises(SolidWorksError, match="read-only"):
            sw.add_configuration("Third")
        assert names(sw)[1:] == ["Second"]
    finally:
        sw.close_part()
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)


# --- component suppression per configuration ---------------------------------


def test_a_component_is_suppressed_in_one_configuration_only(assembly, blocks):
    assembly.insert_component(blocks["block_a"], 0, 0, 0)
    assembly.insert_component(blocks["block_b"], 100, 0, 0)
    first = assembly.list_configurations()["active"]
    assembly.add_configuration("Without B", activate=False)

    done = assembly.set_component_suppression("block_b", True, configuration="Without B")

    assert done["suppressed"] is True and done["configuration"] == "Without B"
    assert done["active"] == first, "the active configuration was not put back"
    assert assembly.activate_configuration("Without B")["suppressed_components"] == ["block_b-1"]
    assert assembly.activate_configuration(first)["suppressed_components"] == []


def test_a_suppressed_component_is_resolved_again(assembly, blocks):
    assembly.insert_component(blocks["block_a"], 0, 0, 0)
    assembly.insert_component(blocks["block_b"], 100, 0, 0)
    assembly.set_component_suppression("block_b", True)
    resolved = assembly.set_component_suppression("block_b", False)
    assert resolved["suppressed"] is False
    assert assembly.activate_configuration(assembly.list_configurations()["active"])["suppressed_components"] == []
