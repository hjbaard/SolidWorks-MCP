"""Integration tests for fix/float, plane, slot, symmetric and width mates and
list_mates, each checked against a hand calculation.

Marked `solidworks` -- they need a running SolidWorks (auto-skipped otherwise).
Parts: the conftest blocks (block_a 40x20x10, block_b 20x20x20) and a slotted
plate built here: 100x60x5 with a 30x6 slot centred at (50, 15) running along
x (end-arc centres x 35 and 65) and a 20x24 slot centred at (50, 42) (sides
y 30 and 54), plus a 6 mm pin, 12 long along its own y.
"""

import pytest

from solidworks_mcp.errors import SolidWorksError

pytestmark = pytest.mark.solidworks


def close_all(sw, component_paths):
    """Close the current assembly and the part windows its components opened."""
    try:
        sw.close_part()
    except SolidWorksError:
        pass
    for path in component_paths:
        sw._sw.CloseDoc(path)


def only(session, name):
    matches = [c for c in session.list_components()["components"] if c["name"].lower().startswith(name)]
    assert len(matches) == 1, f"expected one '{name}', got {[c['name'] for c in matches]}"
    return matches[0]


def two_blocks(assembly, blocks, b_at=(100.0, 0.0, 0.0)):
    """block_a fixed at the origin plus a free block_b at `b_at`."""
    assembly.insert_component(blocks["block_a"], 0, 0, 0)
    assembly.insert_component(blocks["block_b"], *b_at)
    return assembly


def face_index(session, component, test):
    """'#n' of the one face of `component` that `test(face)` picks."""
    found = [f["index"] for f in session.list_faces(component=component)["faces"] if test(f)]
    assert len(found) == 1, f"expected one face, got {found}"
    return f"#{found[0]}"


@pytest.fixture(scope="module")
def slot_parts(sw, tmp_path_factory):
    directory = tmp_path_factory.mktemp("slots")
    sw.new_part()
    sw.add_box(100, 60, 5)
    sw.cut_slot(30, 6, 50, 15)
    sw.cut_slot(20, 24, 50, 42)
    plate = sw.save_part(str(directory / "slotted.sldprt"))["path"]
    sw.close_part()
    sw.new_part()
    sw.add_cylinder(6, 12)
    pin = sw.save_part(str(directory / "pin.sldprt"))["path"]
    sw.close_part()
    return {"plate": plate, "pin": pin}


@pytest.fixture
def slotted(sw, slot_parts, blocks):
    """The plate fixed at the origin and a free pin standing in its small slot
    (axis along z), off-centre at x 44."""
    sw.new_assembly()
    sw.insert_component(slot_parts["plate"], 0, 0, 0)
    sw.insert_component(slot_parts["pin"], 44, 15, -3, fixed=False)
    sw.set_component_transform("pin", 44, 15, -3, rx_deg=90)
    yield sw
    close_all(sw, [*slot_parts.values(), *blocks.values()])


def slot_end(session, x):
    return face_index(session, "slotted", lambda f: "cylinder" in f and f["cylinder"]["radius_mm"] == pytest.approx(3)
                      and f["cylinder"]["point_mm"][0] == pytest.approx(x))


def pin_wall(session):
    return face_index(session, "pin", lambda f: "cylinder" in f)


# --- fixed / floating ---------------------------------------------------------


def test_a_fixed_component_floats_and_is_fixed_again_where_it_is(assembly, blocks):
    two_blocks(assembly, blocks, b_at=(0.0, 0.0, 20.0))
    assembly.set_component_fixed("block_b", True)
    floated = assembly.set_component_fixed("block_b", False)
    assert floated["fixed"] is False and floated["was_fixed"] is True
    assert floated["placement"]["position_mm"] == pytest.approx([0, 0, 20], abs=1e-6)
    fixed = assembly.set_component_fixed("block_b", True)
    assert fixed["fixed"] is True and only(assembly, "block_b")["fixed"] is True


def test_fixing_an_unknown_component_names_the_present_ones(assembly, blocks):
    two_blocks(assembly, blocks)
    with pytest.raises(SolidWorksError, match="block_a"):
        assembly.set_component_fixed("block_z", False)


# --- plane mates --------------------------------------------------------------


def test_a_face_keeps_its_distance_from_an_assembly_plane(assembly, blocks):
    # block_b's -z face lies on its own z=0: 20 mm from the Front plane puts it at z 20
    two_blocks(assembly, blocks, b_at=(100.0, 0.0, 7.0))
    mate = assembly.add_plane_mate("block_b", "-z", "front", mate_type="distance", distance_mm=20)
    assert mate["distance_mm"] == pytest.approx(20, abs=1e-3)
    assert mate["dimension"].endswith(mate["mate"]) or mate["mate"] in mate["dimension"]
    assert only(assembly, "block_b")["position_mm"][2] == pytest.approx(20, abs=1e-3)


def test_a_components_own_plane_centres_it_on_the_assembly_plane(assembly, blocks):
    # block_b's Right plane is its x=0 side; coincident with the assembly's puts it at x 0
    two_blocks(assembly, blocks, b_at=(100.0, 0.0, 30.0))
    mate = assembly.add_plane_mate("block_b", "plane:right", "right")
    assert mate["distance_mm"] == pytest.approx(0, abs=1e-3)
    assert only(assembly, "block_b")["position_mm"][0] == pytest.approx(0, abs=1e-3)


def test_a_components_own_plane_is_measured_where_the_component_is(assembly, blocks):
    # block_b's Front plane is its z=0 face: 25 mm from the assembly's Front
    # plane puts block_b at z 25 or -25. A plane read in assembly coordinates and
    # then moved again would measure 50 and be refused. Between two planes the
    # side follows their normals, not the nearest position (block_b starts at
    # z 7 and went to -25, verified on SW 2023), so flip gives the other side.
    two_blocks(assembly, blocks, b_at=(100.0, 0.0, 7.0))
    sides = []
    for flip in (False, True):
        mate = assembly.add_plane_mate("block_b", "plane:front", "front", mate_type="distance",
                                       distance_mm=25, flip=flip)
        assert mate["distance_mm"] == pytest.approx(25, abs=1e-3)
        sides.append(only(assembly, "block_b")["position_mm"][2])
        assembly.delete_mate(mate["mate"])
        assembly.set_component_transform("block_b", 100, 0, 7)
    assert [abs(z) for z in sides] == pytest.approx([25, 25], abs=1e-3)
    assert sides[0] == pytest.approx(-sides[1], abs=1e-3), "flip did not take the other side"


def test_a_plane_of_a_component_away_from_the_origin_is_a_mate_target(assembly, blocks):
    # block_b fixed at z 40: its Front plane lies at z 40, so block_a's -z face goes there.
    # block_a was inserted first (fixed by SolidWorks), so float it first.
    two_blocks(assembly, blocks, b_at=(100.0, 0.0, 40.0))
    assembly.set_component_fixed("block_a", False)
    assembly.set_component_fixed("block_b", True)
    mate = assembly.add_plane_mate("block_a", "-z", "front", plane_comp="block_b")
    assert mate["distance_mm"] == pytest.approx(0, abs=1e-3)
    assert only(assembly, "block_a")["position_mm"][2] == pytest.approx(40, abs=1e-3)


def test_a_plane_of_another_component_is_a_mate_target(assembly, blocks):
    # block_a sits at the origin: its Top plane is y 0
    two_blocks(assembly, blocks, b_at=(100.0, 15.0, 30.0))
    mate = assembly.add_plane_mate("block_b", "plane:top", "top", plane_comp="block_a")
    assert mate["distance_mm"] == pytest.approx(0, abs=1e-3)
    assert only(assembly, "block_b")["position_mm"][1] == pytest.approx(0, abs=1e-3)


def test_a_plane_mate_against_an_existing_one_is_refused_and_leaves_nothing(assembly, blocks):
    two_blocks(assembly, blocks, b_at=(100.0, 0.0, 7.0))
    assembly.add_plane_mate("block_b", "-z", "front", mate_type="distance", distance_mm=20)
    before = assembly.list_components()
    with pytest.raises(SolidWorksError):
        assembly.add_plane_mate("block_b", "-z", "front", mate_type="distance", distance_mm=30)
    after = assembly.list_components()
    assert after["mates"] == before["mates"], f"the refused mate stayed: {after['mates']}"
    assert after["components"] == before["components"]


def test_an_unknown_plane_lists_the_planes_there_are(assembly, blocks):
    two_blocks(assembly, blocks)
    with pytest.raises(SolidWorksError, match="No plane 'Plane9'"):
        assembly.add_plane_mate("block_b", "-z", "Plane9")


def test_an_unknown_plane_mate_type_is_refused(assembly, blocks):
    two_blocks(assembly, blocks)
    with pytest.raises(SolidWorksError, match="Unknown plane mate type"):
        assembly.add_plane_mate("block_b", "-z", "front", mate_type="angle")


# --- slot mates ---------------------------------------------------------------


@pytest.mark.parametrize("constraint, value, flip, x", [
    ("center", 0, False, 50.0),
    ("distance", 5, False, 60.0),    # 5 mm from the end at x 65
    ("distance", 5, True, 40.0),     # 5 mm from the end at x 35
    ("percent", 25, False, 57.5),    # a quarter of 30 mm from the end at x 65
])
def test_a_pin_sits_where_the_slot_mate_puts_it(slotted, constraint, value, flip, x):
    mate = slotted.add_slot_mate("slotted", slot_end(slotted, 35), "pin", pin_wall(slotted),
                                 constraint=constraint, value=value, flip=flip)
    assert mate["mate_type"] == "slot"
    assert only(slotted, "pin")["position_mm"][:2] == pytest.approx([x, 15], abs=1e-3)


def test_a_free_slot_mate_keeps_the_pin_on_the_slot_axis(slotted):
    slotted.set_component_transform("pin", 44, 16, -3, rx_deg=90)  # 1 mm off the axis
    slotted.add_slot_mate("slotted", slot_end(slotted, 65), "pin", pin_wall(slotted))
    position = only(slotted, "pin")["position_mm"]
    assert position[1] == pytest.approx(15, abs=1e-3)
    assert 35 - 1e-3 <= position[0] <= 65 + 1e-3


def test_a_slot_mate_on_a_flat_pin_face_is_refused_and_leaves_nothing(slotted):
    flat = face_index(slotted, "pin", lambda f: f["type"] == "planar" and f["normal"] == pytest.approx([0, 1, 0]))
    before = slotted.list_components()["mates"]
    with pytest.raises(SolidWorksError, match="not a cylinder"):
        slotted.add_slot_mate("slotted", slot_end(slotted, 35), "pin", flat)
    assert slotted.list_components()["mates"] == before


def test_a_slot_percent_outside_0_to_100_is_refused(slotted):
    with pytest.raises(SolidWorksError, match="0..100"):
        slotted.add_slot_mate("slotted", slot_end(slotted, 35), "pin", pin_wall(slotted),
                              constraint="percent", value=150)


# --- symmetric and width mates ------------------------------------------------


def test_two_faces_mirror_each_other_about_a_plane(assembly, blocks):
    # block_a's +x face lies at x 40; mirrored about the Right plane, block_b's
    # -x face goes to x -40, so block_b spans x -40..-20
    two_blocks(assembly, blocks, b_at=(100.0, 0.0, 30.0))
    mate = assembly.add_symmetric_mate("block_a", "+x", "block_b", "-x", plane="right")
    assert mate["distances_mm"] == pytest.approx([40, -40], abs=1e-3)
    assert only(assembly, "block_b")["position_mm"][0] == pytest.approx(-40, abs=1e-3)


def test_a_tab_is_centred_in_a_groove(slotted, blocks):
    # the big slot's sides lie at y 30 and 54; block_b is 20 wide in y, so centred it spans 32..52
    slotted.insert_component(blocks["block_b"], 120, 35, 10)
    side = lambda y: face_index(slotted, "slotted", lambda f: f["type"] == "planar"  # noqa: E731
                                and abs(f["normal"][1]) == pytest.approx(1) and f["center_mm"][1] == pytest.approx(y))
    mate = slotted.add_width_mate("block_b", "-y", "+y", "slotted", side(30), side(54))
    assert mate["tab_offset_from_centre_mm"] == pytest.approx(0, abs=1e-3)
    # a width mate holds the tab between the faces but not its turn: SolidWorks
    # may turn it over, so the block's box is checked, not its origin
    box = only(slotted, "block_b")["bounding_box_mm"]
    assert [box["min_mm"][1], box["max_mm"][1]] == pytest.approx([32, 52], abs=1e-3), only(slotted, "block_b")


def test_an_unknown_width_constraint_is_refused(slotted, blocks):
    slotted.insert_component(blocks["block_b"], 120, 35, 10)
    with pytest.raises(SolidWorksError, match="Unknown width constraint"):
        slotted.add_width_mate("block_b", "-y", "+y", "slotted", "#0", "#1", constraint="tight")


# --- list_mates ---------------------------------------------------------------


def test_list_mates_names_what_each_mate_holds(slotted):
    end = slot_end(slotted, 35)
    wall = pin_wall(slotted)
    slotted.add_slot_mate("slotted", end, "pin", wall, constraint="center")
    slotted.add_plane_mate("pin", "plane:top", "front", mate_type="distance", distance_mm=3)

    listed = {m["mate_type"]: m for m in slotted.list_mates()["mates"]}

    slot = listed["slot"]
    assert slot["suppressed"] is False and "error" not in slot
    assert {(e["component"], e["kind"], e.get("face")) for e in slot["entities"]} == {
        ("slotted-1", "face", end), ("pin-1", "face", wall)}
    plane = listed["distance"]
    assert {(e["component"], e["kind"]) for e in plane["entities"]} == {("pin-1", "plane"), (None, "plane")}
    assert plane["dimensions"][0]["value"] == pytest.approx(3)


def test_list_mates_can_leave_out_suppressed_mates(slotted):
    mate = slotted.add_slot_mate("slotted", slot_end(slotted, 35), "pin", pin_wall(slotted), constraint="center")
    slotted.suppress_mate(mate["mate"])
    assert [m["name"] for m in slotted.list_mates()["mates"]] == [mate["mate"]]
    assert slotted.list_mates()["mates"][0]["suppressed"] is True
    assert slotted.list_mates(include_suppressed=False)["mates"] == []
