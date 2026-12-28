"""Integration tests: each feature verified against a hand calculation.

Marked `solidworks` -- they need a running SolidWorks (auto-skipped otherwise).
This is the automated regression suite that replaces running the m4_*.py scripts
by hand. Volumes are in mm^3.
"""

import math
import re

import pytest

from solidworks_mcp import binding
from solidworks_mcp.constants import (
    SW_FILE_LOCATIONS_MATERIALS,
    SW_FILE_LOCATIONS_THREAD_PROFILES,
    SW_TOGGLE_DISPLAY_PLANES,
    VIEWS,
)
from solidworks_mcp.errors import SolidWorksError

pytestmark = pytest.mark.solidworks


def vol(result):
    return result["mass_properties"]["volume_mm3"]


def test_box(part):
    assert abs(vol(part.add_box(40, 20, 10)) - 8000) < 0.01


def test_a_template_with_its_planes_in_another_order_still_builds_on_front(part, monkeypatch):
    """A user's template held another plane first: every block came out
    turned, 10 along x instead of 40, and each tool that looks for a face by
    its direction missed it. SolidWorks will not move a default plane, so the
    tree is read here as such a template gives it: Right, Top, Front."""
    in_tree_order = part._ref_planes
    monkeypatch.setattr(part, "_ref_planes", lambda: list(reversed(in_tree_order()[:3])) + in_tree_order()[3:])

    part.add_box(40, 20, 10)

    box = part.get_bounding_box()["bounding_box_mm"]
    assert box["min_mm"] == pytest.approx([0, 0, 0], abs=1e-6), box
    assert box["max_mm"] == pytest.approx([40, 20, 10], abs=1e-6), f"the block was not built on the Front plane: {box}"
    hole = part.add_hole_on_face(4, "+x", 40, 10, 5, depth_mm=5)
    assert abs(vol(hole) - (8000 - math.pi * 4 * 5)) < 0.01


def test_set_dimension_turns_an_angle_in_degrees(part):
    """180 used to land as 0.18 radians: the ring came out 10 degrees, not half."""
    full = vol(part.add_revolved_profile([[5, 0], [10, 0], [10, 10], [5, 10]], 360))
    [angle] = [d["name"] for d in part.list_dimensions()["dimensions"] if d["unit"] == "deg"]
    half = part.set_dimension(angle, 180)
    assert half["applied"] and half["new_value_deg"] == pytest.approx(180)
    assert vol(half) == pytest.approx(full / 2, rel=1e-6)


def hole_centre(part):
    [point] = [f["cylinder"]["point_mm"] for f in part.list_faces()["faces"] if "cylinder" in f]
    return point


def test_a_hole_measured_from_the_edges_follows_its_block(part):
    """Dimensioned from the origin, a hole stays where it was when its block
    grows. from_edges dimensions it from the face's nearest edges, as a person
    would: 10 mm in from the right edge, 5 from the front, and there it stays."""
    box = part.add_box(40, 20, 10)
    hole = part.add_hole_on_face(4, "+z", 30, 5, 10, from_edges=True)
    assert hole["fully_defined"] is True
    sizes = {d["name"]: d["value"] for d in part.list_dimensions(contains=hole["dimensions"]["x"].split("@")[1])["dimensions"]}
    assert sizes[hole["dimensions"]["x"]] == pytest.approx(10) and sizes[hole["dimensions"]["y"]] == pytest.approx(5)
    assert hole["measured_from"]["x"]["edge_mm"][0][0] == pytest.approx(40)
    part.set_dimension(box["dimensions"]["width"], 60)
    assert hole_centre(part) == pytest.approx([50, 5, 5], abs=1e-3), "the hole did not stay 10 mm from the right edge"


def test_a_boss_measured_from_the_edges_follows_its_block(part):
    box = part.add_box(40, 20, 10)
    part.add_boss_on_face(6, "+z", 8, 15, 10, 4, from_edges=True)
    part.set_dimension(box["dimensions"]["height"], 30)
    centres = [f["cylinder"]["point_mm"] for f in part.list_faces()["faces"] if "cylinder" in f]
    assert centres[0][:2] == pytest.approx([8, 25], abs=1e-3), "the boss did not stay 5 mm from the back edge"


def test_from_edges_needs_straight_edges_on_the_face(part):
    part.add_disc(40, 10)
    with pytest.raises(SolidWorksError, match="straight edge"):
        part.add_hole_on_face(4, "+z", 5, 5, 10, from_edges=True)


def test_set_dimension_names_the_features_it_breaks(part):
    """Lengthening a window early in the tree broke a later Split ('error 1')
    and every hole after it, while set_dimension only said 'applied'. A block
    made narrower leaves its hole at x = 35 in the air: the cut fails."""
    box = part.add_box(40, 20, 10)
    part.add_hole(4, 35, 10)
    narrower = part.set_dimension(box["dimensions"]["width"], 20)
    assert narrower["applied"]
    broken = [f["name"] for f in narrower["broken_features"]]
    assert len(broken) == 1 and broken[0] != "BlockExtrude", f"the hole that lost its block was not named: {broken}"
    [hole] = narrower["broken_features"]
    assert (hole["code"], hole["cause"]) == (71, "the cut does not meet the part")
    assert hole["message"] and not hole["message"].startswith(hole["name"])
    back = part.set_dimension(box["dimensions"]["width"], 40)
    assert back["broken_features"] == []


def test_a_fillet_made_too_large_says_why(part, monkeypatch):
    """Code 1 is "unknown"; SolidWorks' own message is not. It keeps messages
    until they are read, so those of an earlier break are dropped first."""
    part.add_box(40, 30, 10)
    fillet = part.add_fillet(1, "all", name="Round")
    [radius] = [d["name"] for d in part.list_dimensions(contains="Round")["dimensions"]]
    for metres in (0.020, 0.001):  # broken and mended without a tool reading the messages
        part._write_dimension(part._dimension(radius), metres)
    taken, take = [], part._take_messages
    monkeypatch.setattr(part, "_take_messages", lambda: taken.append(take()) or taken[-1])
    [broken] = part.set_dimension(radius, 20)["broken_features"]
    assert (broken["name"], broken["code"]) == (fillet["feature"], 1) and broken["message"]
    earlier, own = taken
    assert part._message_about("Round", earlier) and part._message_about("Round", own) == broken["message"]
    assert part.set_dimension(radius, 1)["broken_features"] == []


HOLE_AREA = math.pi * 2 ** 2  # diameter 4


def test_a_blind_hole_is_made_through_and_back(part):
    """set_dimension changes a depth, but not a blind end into a through one."""
    part.add_box(40, 20, 10)
    hole = part.add_hole_on_face(4, "+z", 20, 10, 10, depth_mm=5)
    through = part.set_extrusion_end(hole["feature"], up_to="all")
    assert vol(through) == pytest.approx(8000 - 10 * HOLE_AREA)
    assert through["old_end"] == {"end": "blind", "depth_mm": 5} and through["new_end"] == {"end": "all"}
    assert through["broken_features"] == [] and through["dimensions"] == {}
    blind = part.set_extrusion_end(hole["feature"], depth_mm=3)
    assert vol(blind) == pytest.approx(8000 - 3 * HOLE_AREA)
    assert "second_end" not in blind
    deeper = part.set_dimension(blind["dimensions"]["depth"], 4)
    assert vol(deeper) == pytest.approx(8000 - 4 * HOLE_AREA), "the depth it named is not the hole's"


def test_a_cut_up_to_the_next_face_stops_in_the_gap(part):
    """Two 10 mm plates 10 mm apart, joined by a wall at x 30..40: a hole up to
    the next face goes through the top plate only, through all both."""
    part.add_box(40, 20, 30)
    part.cut_profile_through_plane([[0, -10], [30, -10], [30, -20], [0, -20]], "top")
    solid = vol(part.get_mass_properties())
    hole = part.add_hole_on_face(4, "+z", 10, 10, 30)
    assert vol(hole) == pytest.approx(solid - 20 * HOLE_AREA)
    assert vol(part.set_extrusion_end(hole["feature"], up_to="next")) == pytest.approx(solid - 10 * HOLE_AREA)


def test_a_boss_is_made_to_end_on_the_next_face(part):
    """A post from z = 30 down, 5 deep, ends in the air; up to next it lands on the block at z = 10."""
    part.add_box(40, 20, 10)
    plane = part.add_plane("front", offset_mm=30)["plane"]
    sketch = part.add_sketch(plane, [5, 5], [{"line": [10, 5]}, {"line": [10, 10]}, {"line": [5, 10]},
                                             {"line": [5, 5]}])
    post = part.extrude_sketch(sketch["sketch"], 5, reverse=True)
    assert vol(post) == pytest.approx(8000 + 25 * 5)
    assert vol(part.set_extrusion_end(post["feature"], up_to="next")) == pytest.approx(8000 + 25 * 20)
    assert vol(part.set_extrusion_end(post["feature"], depth_mm=20)) == pytest.approx(8000 + 25 * 20)


def test_an_end_the_feature_cannot_take_leaves_it_as_it_was(part):
    """The block has nothing ahead of it to end on."""
    box = part.add_box(40, 20, 10)
    with pytest.raises(SolidWorksError, match="The part is as it was"):
        part.set_extrusion_end(box["feature"], up_to="next")
    assert vol(part.get_mass_properties()) == pytest.approx(8000)
    assert part.rebuild()["rebuild_ok"]
    assert vol(part.set_dimension(box["depth_dimension"], 12)) == pytest.approx(9600)


def test_a_refused_end_leaves_the_face_it_ended_on(part, monkeypatch):
    """A 5 x 5 post beside the block, from z = 30 down to the level of its top
    face at z = 10, has no next face below it: SolidWorks refuses that itself.
    An end it takes but the feature then fails on is written back; the failure
    is played here, the change and the writing back are real. Both times the
    post still ends on that face: it follows when the block grows to 20."""
    box = part.add_box(40, 20, 10)
    plane = part.add_plane("front", offset_mm=30)["plane"]
    sketch = part.add_sketch(plane, [50, 5], [{"line": [55, 5]}, {"line": [55, 10]}, {"line": [50, 10]},
                                              {"line": [50, 5]}])
    post = part.extrude_sketch(sketch["sketch"], up_to="@30, 10, 10", reverse=True)
    assert vol(post) == pytest.approx(8000 + 25 * 20)
    with pytest.raises(SolidWorksError, match="The part is as it was"):
        part.set_extrusion_end(post["feature"], up_to="next")
    assert vol(part.set_dimension(box["depth_dimension"], 20)) == pytest.approx(16000 + 25 * 10)

    with monkeypatch.context() as played:
        played.setattr(part, "_failing_features", lambda: [{"name": post["feature"], "cause": "played failure"}])
        with pytest.raises(SolidWorksError, match="played failure. The part is as it was"):
            part.set_extrusion_end(post["feature"], depth_mm=5)
    assert vol(part.get_mass_properties()) == pytest.approx(16000 + 25 * 10)
    assert vol(part.set_dimension(box["depth_dimension"], 10)) == pytest.approx(8000 + 25 * 20)

    blind = part.set_extrusion_end(post["feature"], depth_mm=5)
    assert blind["old_end"] == {"end": "face"} and vol(blind) == pytest.approx(8000 + 25 * 5)


def test_a_depth_an_equation_drives_is_refused(part):
    box = part.add_box(40, 20, 10)
    part.set_equation(f'"{box["depth_dimension"]}" = 10')
    with pytest.raises(SolidWorksError, match="follows the equation.*The part is as it was"):
        part.set_extrusion_end(box["feature"], depth_mm=15)
    assert vol(part.get_mass_properties()) == pytest.approx(8000)


def test_set_extrusion_end_names_the_features_it_breaks(part):
    """A hole in the side of a 30 high block, at z = 25, is off the part once the block is 10 high."""
    box = part.add_box(40, 20, 30)
    hole = part.add_hole_on_face(4, "+x", 40, 10, 25)
    lower = part.set_extrusion_end(box["feature"], depth_mm=10)
    assert [f["name"] for f in lower["broken_features"]] == [hole["feature"]]
    assert part.set_extrusion_end(box["feature"], depth_mm=30)["broken_features"] == []


def test_the_second_direction_of_an_extrusion_stays(part):
    """A person's block that also runs 5 mm backwards, set through the API: no tool makes one."""
    box = part.add_box(40, 20, 10)
    feature = part._history_feature(box["feature"])
    data = part._extrusion_data(feature)
    data.BothDirections = True
    data.SetEndCondition(False, 0)
    data.SetDepth(False, 0.005)
    assert feature.ModifyDefinition(data, part._model, None)
    longer = part.set_extrusion_end(box["feature"], depth_mm=20)
    assert vol(longer) == pytest.approx(800 * (20 + 5))
    assert longer["second_end"] == {"end": "blind", "depth_mm": 5}


def test_a_cut_through_all_both_ways_shows_its_second_end(part):
    """Made 5 mm deep it kept its volume and only said 'new_end' 5 mm: the
    second direction still runs through all."""
    part.add_box(40, 20, 10)
    cut = part.cut_profile_through_plane([[5, 5], [10, 5], [10, 10], [5, 10]], "front")
    shorter = part.set_extrusion_end(cut["feature"], depth_mm=5)
    assert shorter["new_end"] == {"end": "blind", "depth_mm": 5}
    assert shorter["second_end"] == {"end": "all"}
    assert vol(shorter) == pytest.approx(8000 - 25 * 10)


def test_through_all_is_refused_for_a_boss(part):
    """SolidWorks took it, and made the 10 mm block 1 m long."""
    box = part.add_box(40, 20, 10)
    boss = part.add_boss_on_face(6, "+z", 10, 10, 10, 4)
    for name in (box["feature"], boss["feature"]):
        with pytest.raises(SolidWorksError, match="through all is for a cut"):
            part.set_extrusion_end(name, up_to="all")


def test_the_end_of_a_suppressed_extrusion_is_refused(part):
    part.add_box(40, 20, 10)
    hole = part.add_hole(4, 10, 10)
    part.suppress_feature(hole["feature"])
    with pytest.raises(SolidWorksError, match="suppressed"):
        part.set_extrusion_end(hole["feature"], depth_mm=5)


def test_set_extrusion_end_refuses_other_features(part):
    part.add_box(40, 20, 10)
    fillet = part.add_fillet(2, "z")
    for name in (fillet["feature"], part.list_features()["features"][0]["name"]):
        with pytest.raises(SolidWorksError, match="not an extrusion"):
            part.set_extrusion_end(name, up_to="all")


def test_set_dimension(part):
    box = part.add_box(40, 20, 10)
    assert abs(vol(part.set_dimension(box["depth_dimension"], 25)) - 20000) < 0.01


def test_a_points_coordinate_takes_its_sign(part):
    """x3 is the top-left corner's x, to SolidWorks a distance from the origin:
    -5 put the corner at x = -5 but read back 5, 'not applied', and a later 3
    left it on that side, at -3, reported as applied. A trapezoid 10 high,
    20 along the bottom, its top from the corner to x = 20, 5 deep."""
    x3 = part.add_extruded_profile([[0, 0], [20, 0], [20, 10], [8, 10]], 5)["dimensions"]["x3"]
    across = part.set_dimension(x3, -5)
    assert across["applied"] and across["new_value_mm"] == pytest.approx(-5) and across["old_value_mm"] == 8
    assert vol(across) == pytest.approx((20 + 25) / 2 * 10 * 5)
    # on the negative side already, -4 must not send it across to +4
    assert part.set_dimension(x3, -4)["new_value_mm"] == pytest.approx(-4)
    back = part.set_dimension(x3, 3)
    assert back["applied"] and back["new_value_mm"] == pytest.approx(3)
    assert vol(back) == pytest.approx((20 + 17) / 2 * 10 * 5), "the corner stayed at x = -3"


def test_a_negative_size_is_refused(part):
    box = part.add_box(40, 20, 10)
    with pytest.raises(SolidWorksError, match="cannot be negative"):
        part.set_dimension(box["depth_dimension"], -7)


def test_a_dimension_an_equation_drives_is_refused_by_its_equation(part):
    """SolidWorks ignores the write: set_dimension said ok, applied false, and
    an agent read on as if the part had changed. A 20 x 10 box whose depth
    follows the width: 5."""
    box = part.add_box(20, 10, 5)
    width, depth = box["dimensions"]["width"], box["dimensions"]["depth"]
    part.set_equation(f'"{depth}" = "{width}" / 4')
    [equation] = [e["equation"] for e in part.list_equations()["equations"]]
    with pytest.raises(SolidWorksError, match=re.escape(equation)):
        part.set_dimension(depth, 9)
    assert vol(part.get_mass_properties()) == pytest.approx(1000), "the refused write changed the part"


def test_a_value_solidworks_keeps_out_is_refused(part):
    """SolidWorks ignores a width of 0 without a word: set_dimension said ok
    with applied false, and the sketch was left 'invalid solution' (the part
    fixture fails on that). A 20 x 10 x 5 box."""
    box = part.add_box(20, 10, 5)
    with pytest.raises(SolidWorksError, match="stays at 20 mm"):
        part.set_dimension(box["dimensions"]["width"], 0)
    assert vol(part.get_mass_properties()) == pytest.approx(1000), "the refused write changed the part"


def test_cylinder(part):
    assert abs(vol(part.add_cylinder(20, 20)) - math.pi * 100 * 20) < 0.1


def test_cone_frustum(part):
    rb, rt, h = 10, 5, 20
    expected = math.pi * h / 3 * (rb * rb + rb * rt + rt * rt)
    assert abs(vol(part.add_cone(20, 10, 20)) - expected) < 0.1


def test_disc(part):
    assert abs(vol(part.add_disc(40, 10)) - math.pi * 20 ** 2 * 10) < 0.1


def test_a_rounded_tab_between_two_points(part):
    # a stadium from (10, 10) to (40, 25), 8 wide: the arcs are centred on the
    # points themselves, so nothing has to be worked out by hand
    length = math.hypot(30, 15)
    tab = part.add_extruded_slot([10, 10], [40, 25], 8, 5)

    assert abs(vol(tab) - (8 * length + math.pi * 4 ** 2) * 5) < 0.01
    box = tab["mass_properties"]["bounding_box_mm"]
    assert box["min_mm"][:2] == pytest.approx([6, 6], abs=1e-6) and box["max_mm"][:2] == pytest.approx([44, 29], abs=1e-6)
    longer = part.set_dimension(tab["dimensions"]["end2_x"], 50)
    assert abs(vol(longer) - (8 * math.hypot(40, 15) + math.pi * 4 ** 2) * 5) < 0.01, "the end did not move"


def test_a_disc_off_the_origin_keeps_its_centre_as_dimensions(part):
    # a round foot core at x = 69, y = 10: before, only a disc at the origin existed
    disc = part.add_disc(20, 5, x_mm=69, y_mm=10)

    assert abs(vol(disc) - math.pi * 10 ** 2 * 5) < 0.1
    assert disc["mass_properties"]["bounding_box_mm"]["min_mm"][:2] == pytest.approx([59, 0], abs=1e-6)
    moved = part.set_dimension(disc["dimensions"]["x"], 80)
    assert moved["mass_properties"]["bounding_box_mm"]["min_mm"][0] == pytest.approx(70, abs=1e-6), (
        "the disc did not follow its x dimension"
    )


def test_revolve_cylinder(part):
    # general revolve reproduces a cylinder: r=10, h=20
    got = vol(part.add_revolved_profile([[0, 0], [10, 0], [10, 20], [0, 20]]))
    assert abs(got - math.pi * 100 * 20) < 0.1


def test_revolve_ring(part):
    # profile offset from the axis -> annular ring: outer 10, inner 5, height 2
    got = vol(part.add_revolved_profile([[5, 0], [10, 0], [10, 2], [5, 2]]))
    assert abs(got - math.pi * (10 ** 2 - 5 ** 2) * 2) < 0.1


def test_revolve_partial(part):
    # 180 deg revolve removes exactly half the volume
    got = vol(part.add_revolved_profile([[0, 0], [10, 0], [10, 20], [0, 20]], 180))
    assert abs(got - math.pi * 100 * 20 / 2) < 0.1


def test_revolve_angle_360_full_volume(part):
    # 360 is the inclusive upper bound -> full revolve, must NOT raise
    got = vol(part.add_revolved_profile([[0, 0], [10, 0], [10, 20], [0, 20]], 360))
    assert abs(got - math.pi * 100 * 20) < 0.1


def test_revolve_negative_radius_raises(part):
    # profile crossing the axis (negative r) must fail fast, not build a garbage solid
    with pytest.raises(SolidWorksError):
        part.add_revolved_profile([[5, 0], [-5, 0], [-5, 10], [5, 10]])


def test_revolve_on_axis_raises(part):
    # all radii 0 -> profile lies on the axis (zero-volume); must fail fast
    with pytest.raises(SolidWorksError):
        part.add_revolved_profile([[0, 0], [0, 10], [0, 20]])


def test_revolve_angle_zero_raises(part):
    with pytest.raises(SolidWorksError):
        part.add_revolved_profile([[0, 0], [10, 0], [10, 20], [0, 20]], 0)


def test_revolve_angle_over_360_raises(part):
    with pytest.raises(SolidWorksError):
        part.add_revolved_profile([[0, 0], [10, 0], [10, 20], [0, 20]], 361)


def test_swept_pipe_straight(part):
    # straight 50 mm path, Ø10 -> cylinder r=5: pi*25*50 (Pappus)
    got = vol(part.add_swept_pipe([[0, 0], [50, 0]], 10))
    assert abs(got - math.pi * 25 * 50) < 0.5


def test_swept_pipe_L_bend(part):
    # L path with 10 mm bend: length = 20 + 20 + (pi/2)*10; Ø10 -> pi*25*length
    length = 20 + 20 + math.pi / 2 * 10
    got = vol(part.add_swept_pipe([[0, 0], [30, 0], [30, 30]], 10, 10))
    assert abs(got - math.pi * 25 * length) < 0.5


def test_swept_pipe_S_bend(part):
    # S-path: left turn then right turn -> exercises BOTH arc directions end-to-end.
    # straights 30+20+30 = 80, two quarter arcs = 2*(pi/2)*10 = 10*pi
    length = 80 + 10 * math.pi
    got = vol(part.add_swept_pipe([[0, 0], [40, 0], [40, 40], [80, 40]], 10, 10))
    assert abs(got - math.pi * 25 * length) < 0.5


def test_swept_pipe_zero_diameter_raises(part):
    with pytest.raises(SolidWorksError):
        part.add_swept_pipe([[0, 0], [50, 0]], 0)


def test_swept_profile_straight_box(part):
    # rect 20x10 swept straight 40 along +X -> box (profile+path mechanism)
    rect = [[-10, -5], [10, -5], [10, 5], [-10, 5]]
    got = vol(part.add_swept_profile(rect, [[0, 0], [40, 0]]))
    assert abs(got - 20 * 10 * 40) < 0.5


def test_swept_profile_L_bend(part):
    # rect 20x10 (area 200) along an L path (R10) -> Pappus: area * path_length
    rect = [[-10, -5], [10, -5], [10, 5], [-10, 5]]
    length = 20 + 20 + math.pi / 2 * 10
    got = vol(part.add_swept_profile(rect, [[0, 0], [30, 0], [30, 30]], 10))
    assert abs(got - 200 * length) < 0.5


def test_swept_profile_draws_u_along_minus_z_and_v_along_y(part):
    """The docs said u runs along +Y and v along +Z; a cross-section placed by
    them came out turned a quarter. The profile is off-centre and wider in u
    than in v, so a swap or a flipped sign each land somewhere else."""
    profile = [[-5, -2], [15, -2], [15, 8], [-5, 8]]  # u -5..15, v -2..8
    bbox = part.add_swept_profile(profile, [[0, 0], [40, 0]])["mass_properties"]["bounding_box_mm"]
    # u -> z = -u (-15..5), v -> y = v (-2..8)
    assert bbox["min_mm"] == pytest.approx([0, -2, -15], abs=1e-6) and \
        bbox["max_mm"] == pytest.approx([40, 8, 5], abs=1e-6), \
        f"the cross-section does not lie as documented (u along -z, v along +y): {bbox}"


def test_loft_two_squares(part):
    # ruled loft between square side 40 @ z=0 and side 20 @ z=30 -> prismatoid
    # V = h/6 * (a^2 + (a+b)^2 + b^2) = 30/6 * (1600 + 3600 + 400) = 28000
    sq_a = [[-20, -20], [20, -20], [20, 20], [-20, 20]]
    sq_b = [[-10, -10], [10, -10], [10, 10], [-10, 10]]
    got = vol(part.add_lofted_solid([sq_a, sq_b], [0, 30]))
    assert abs(got - 28000) < 1.0


SW_VISIBILITY_HIDE = 1  # swVisibilityState_e.swVisibilityStateHide


def test_loft_hides_its_helper_planes(part):
    """The offset planes a loft needs are construction geometry: left visible, they
    clutter every screenshot the agent takes to check its work."""
    squares = [[[-s, -s], [s, -s], [s, s], [-s, s]] for s in (20, 15, 10)]
    part.add_lofted_solid(squares, [0, 20, 40])

    helpers = part._ref_planes()[3:]  # after Front, Top and Right
    assert len(helpers) == 2
    visible = [p.Name for p in helpers if p.Visible != SW_VISIBILITY_HIDE]
    assert not visible, f"the loft left its helper planes visible: {visible}"


def test_loft_length_mismatch_raises(part):
    sq = [[-10, -10], [10, -10], [10, 10], [-10, 10]]
    with pytest.raises(SolidWorksError):
        part.add_lofted_solid([sq, sq], [0])


def test_loft_heights_not_increasing_raises(part):
    sq = [[-10, -10], [10, -10], [10, 10], [-10, 10]]
    with pytest.raises(SolidWorksError):
        part.add_lofted_solid([sq, sq], [0, 0])


def test_loft_single_profile_raises(part):
    sq = [[-10, -10], [10, -10], [10, 10], [-10, 10]]
    with pytest.raises(SolidWorksError):
        part.add_lofted_solid([sq], [0])


# L-bracket 60 x 60, walls 5 thick, 40 deep: (60*5 + 5*55) * 40 = 23000 mm^3.
L_BRACKET = [[0, 0], [60, 0], [60, 5], [5, 5], [5, 60], [0, 60]]


@pytest.mark.parametrize("start,end", [((35, 5), (5, 35)), ((5, 35), (35, 5))])
def test_rib_gusset_fills_the_inner_corner(part, start, end):
    # gusset from the base (y=5) to the wall (x=5) at mid-depth, 4 thick:
    # triangle with legs 30 and 30 -> 450 mm^2 * 4 = 1800 mm^3, either end order
    part.add_extruded_profile(L_BRACKET, 40)
    got = vol(part.add_rib(start, end, (5, 5), 4, 20))
    assert abs(got - 24800) < 0.5, f"gusset added {got - 23000:.1f} mm^3, expected 1800"


def test_rib_hides_its_helper_plane(part):
    part.add_extruded_profile(L_BRACKET, 40)
    part.add_rib((35, 5), (5, 35), (5, 5), 4, 20)
    helpers = part._ref_planes()[3:]  # after Front, Top and Right
    assert len(helpers) == 1 and helpers[0].Visible == SW_VISIBILITY_HIDE, (
        "the rib's offset plane is left visible and clutters screenshots"
    )


@pytest.mark.parametrize("points", [
    [[20.0, 0.0], [0.0, 0.0], [0.0, 10.0], [20.007, 10.0]],   # closing segment nearly vertical
    [[0.0, 0.0], [20.0, 0.0], [20.007, 10.0], [0.0, 10.0]],   # a middle segment nearly vertical
])
def test_profile_is_drawn_exactly_not_snapped(part, points):
    """SolidWorks' automatic relations snap a nearly vertical line to vertical:
    a closing segment then fails outright ('Could not create line segment'),
    a middle one silently moves the point. Real outlines (meshes, splines) are
    full of such segments. Area 200.035 mm^2 exactly, not the snapped 200."""
    got = vol(part.add_extruded_profile(points, 5))
    assert abs(got - 1000.175) < 0.01, f"volume {got:.3f}: the outline was snapped, not drawn as given"


def test_cut_through_plane_removes_a_wedge_across_the_part(part):
    # triangle on the Right plane (x = 0), legs 5 (z) and 10 (y) -> 25 mm^2,
    # cut through all in x across the 40-wide box: 8000 - 25*40 = 7000
    part.add_box(40, 20, 10)
    got = vol(part.cut_profile_through_plane([[0, 20, 10], [0, 20, 5], [0, 10, 10]], "right"))
    assert abs(got - 7000) < 0.01


def test_cut_through_plane_with_depth_is_centred_on_the_plane(part):
    # 4 x 4 rectangle on the Right plane, 30 deep centred on x = 0 -> x -15..15,
    # fully inside the Ø40 disc at y <= 9: removes 30*4*4 = 480. A one-sided
    # 30 mm cut would be clipped by the disc edge and remove only ~290.
    disc = vol(part.add_disc(40, 10))
    got = vol(part.cut_profile_through_plane([[0, 5, 2], [0, 9, 2], [0, 9, 6], [0, 5, 6]], "right", 30))
    assert abs(disc - got - 480) < 0.01, f"removed {disc - got:.3f} mm^3, a centred 30 mm cut removes 480"


def test_cut_through_plane_rejects_a_point_off_the_plane(part):
    part.add_box(40, 20, 10)
    with pytest.raises(SolidWorksError):
        part.cut_profile_through_plane([[1, 20, 10], [0, 20, 5], [0, 10, 10]], "right")


def _iso_groove_mm3_per_mm(d, p, inner_width, outer_width):
    """Thread groove volume per mm of thread length, by hand.

    The groove is the ISO basic trapezoid (depth 5*sqrt(3)/16 * P, from the minor
    to the major radius) swept along a helix. A profile in a plane through the
    axis, swept helically, fills area * (centroid circumference) per turn, so per
    mm of length: area * 2*pi*r_centroid / P.
    """
    h = 5 * math.sqrt(3) / 16 * p
    area = (inner_width + outer_width) / 2 * h
    r_centroid = (d / 2 - h) + h * (inner_width + 2 * outer_width) / (3 * (inner_width + outer_width))
    return area * 2 * math.pi * r_centroid / p


def test_external_thread_cuts_the_iso_groove(part):
    # M10x1.5 on a Ø10 rod, 20 mm from the top face: the groove is the nut's
    # tooth, P/4 wide at the minor radius and 7P/8 at the major radius
    rod = vol(part.add_disc(10, 40))
    removed = rod - vol(part.add_thread("M10x1.5", 0, 0, 40, 20))
    expected = 20 * _iso_groove_mm3_per_mm(10, 1.5, 1.5 / 4, 7 * 1.5 / 8)
    assert abs(removed - expected) < 0.001 * expected, (
        f"removed {removed:.3f} mm^3; an M10x1.5 groove over 20 mm is {expected:.3f}"
    )


def test_internal_thread_cuts_the_iso_groove(part):
    # M10x1.5 in a hole of the ISO basic minor diameter (10 - 1.082532*1.5),
    # 12 mm deep: the groove is the bolt's tooth, 3P/4 wide inside, P/8 outside
    part.add_box(30, 30, 20)
    block = vol(part.add_hole(8.376202, 15, 15))
    removed = block - vol(part.add_thread("M10x1.5", 15, 15, 20, 12, internal=True))
    expected = 12 * _iso_groove_mm3_per_mm(10, 1.5, 3 * 1.5 / 4, 1.5 / 8)
    # SolidWorks' tap profile runs ~0.06% leaner than the ISO basic trapezoid
    assert abs(removed - expected) < 0.002 * expected, (
        f"removed {removed:.3f} mm^3; an M10x1.5 tapped groove over 12 mm is {expected:.3f}"
    )


@pytest.mark.parametrize("size, name, inches, per_inch", [
    ("3/8-16", "0.3750-16", 0.375, 16), ("#10-24", "#10-24", 0.190, 24)])
def test_external_inch_thread_cuts_the_unified_groove(part, size, name, inches, per_inch):
    # the unified basic profile is the ISO one, with the pitch from the threads per inch
    d, p = inches * 25.4, 25.4 / per_inch
    rod = vol(part.add_disc(d, 30))
    result = part.add_thread(size, 0, 0, 30, 15)
    assert result["thread"]["size"] == name
    assert result["thread"]["pitch_mm"] == pytest.approx(p, abs=1e-4)
    removed = rod - vol(result)
    expected = 15 * _iso_groove_mm3_per_mm(d, p, p / 4, 7 * p / 8)
    assert abs(removed - expected) < 0.002 * expected, (
        f"removed {removed:.3f} mm^3; a {size} groove over 15 mm is {expected:.3f}"
    )


def test_internal_inch_thread_cuts_the_unified_groove(part):
    d, p = 9.525, 25.4 / 16
    part.add_box(30, 30, 20)
    block = vol(part.add_hole(d - 5 * math.sqrt(3) / 8 * p, 15, 15))
    removed = block - vol(part.add_thread("3/8-16", 15, 15, 20, 12, internal=True))
    expected = 12 * _iso_groove_mm3_per_mm(d, p, 3 * p / 4, p / 8)
    assert abs(removed - expected) < 0.002 * expected, (
        f"removed {removed:.3f} mm^3; a 3/8-16 tapped groove over 12 mm is {expected:.3f}"
    )


@pytest.mark.parametrize("size, valid", [("3/8-17", "0.3750-16"), ("10-24", "#10-24")])
def test_an_inch_size_not_in_the_library_is_refused(part, size, valid):
    rod = vol(part.add_disc(9.525, 30))
    with pytest.raises(SolidWorksError, match=valid):
        part.add_thread(size, 0, 0, 30, 15)
    assert vol(part.get_mass_properties()) == pytest.approx(rod)


def test_a_thread_is_cut_while_the_profiles_folder_is_an_older_releases(part):
    """The setting an upgrade leaves behind; the user's own is put back."""
    sw = part._sw
    folder = sw.GetUserPreferenceStringValue(SW_FILE_LOCATIONS_THREAD_PROFILES)
    gone = re.sub(r"SOLIDWORKS \d{4}", "SOLIDWORKS 2001", folder)
    if gone == folder:
        pytest.skip("the thread profiles are not in a release's own folder")
    rod = vol(part.add_disc(10, 40))
    sw.SetUserPreferenceStringValue(SW_FILE_LOCATIONS_THREAD_PROFILES, gone)
    try:
        threaded = vol(part.add_thread("M10x1.5", 0, 0, 40, 20))
        assert threaded < rod
        assert sw.GetUserPreferenceStringValue(SW_FILE_LOCATIONS_THREAD_PROFILES) == gone, "the tool changed a setting"
        assert part.rebuild()["rebuild_ok"], "the thread does not survive a rebuild once the setting is back"
        assert vol(part.get_mass_properties()) == pytest.approx(threaded)
    finally:
        sw.SetUserPreferenceStringValue(SW_FILE_LOCATIONS_THREAD_PROFILES, folder)


def test_thread_rejects_a_size_solidworks_accepts_silently(part):
    """SolidWorks takes 'M10x1.3' without complaint and cuts a meaningless
    groove, so the size must be checked against the thread-profile library."""
    part.add_disc(10, 40)
    with pytest.raises(SolidWorksError, match="M10x1.5"):  # lists the valid M10 sizes
        part.add_thread("M10x1.3", 0, 0, 40, 20)


def test_internal_thread_in_a_tap_drill_hole_names_the_minor_diameter(part):
    # SolidWorks shifts a tapped thread with the hole, so an Ø8.5 hole would
    # give an oversized M10: refuse it and say which hole is needed
    part.add_box(30, 30, 20)
    part.add_hole(8.5, 15, 15)
    with pytest.raises(SolidWorksError, match="8.376"):
        part.add_thread("M10x1.5", 15, 15, 20, 12, internal=True)


def test_thread_without_an_edge_at_the_point_raises(part):
    part.add_disc(10, 40)
    with pytest.raises(SolidWorksError):
        part.add_thread("M10x1.5", 30, 30, 40, 20)


def test_rib_toward_empty_side_raises(part):
    # toward a point outside the bracket: nothing for the rib to grow into
    part.add_extruded_profile(L_BRACKET, 40)
    with pytest.raises(SolidWorksError):
        part.add_rib((35, 5), (5, 35), (50, 50), 4, 20)


def test_round_flange(part):
    # disc + centre bore + bolt hole + 6x circular pattern = a round flange
    part.add_disc(80, 15)
    part.add_hole(20, 0, 0, name="Bore")
    part.add_hole(10, 30, 0, name="Bolt")
    r = part.add_circular_pattern(6, 0, 0)
    expected = math.pi * 15 * (40 ** 2 - 10 ** 2 - 6 * 5 ** 2)
    assert abs(vol(r) - expected) < 0.5


def test_extruded_profile(part):
    # L-bracket, shoelace area 1800 mm^2
    pts = [[0, 0], [60, 0], [60, 20], [20, 20], [20, 50], [0, 50]]
    assert abs(vol(part.add_extruded_profile(pts, 10)) - 18000) < 0.1


def test_extruded_profile_explicitly_closed(part):
    # repeating the first point must give the same result (ring normalised)
    pts = [[0, 0], [40, 0], [40, 20], [0, 0]]  # triangle, area 400
    assert abs(vol(part.add_extruded_profile(pts, 10)) - 4000) < 0.1


def test_extruded_spline_circle_approx(part):
    # a closed spline through 24 points on a circle r=20 approximates the circle;
    # extruded 10 mm -> volume ~= pi*r^2*h (spline area is not analytic, so loose tol)
    pts = [[20 * math.cos(2 * math.pi * i / 24), 20 * math.sin(2 * math.pi * i / 24)]
           for i in range(24)]
    assert abs(vol(part.add_extruded_spline(pts, 10)) - math.pi * 400 * 10) < 30


def test_extruded_spline_too_few_points_raises(part):
    with pytest.raises(SolidWorksError):
        part.add_extruded_spline([[0, 0], [10, 0]], 5)


def test_hole(part):
    part.add_box(40, 20, 10)
    assert abs(vol(part.add_hole(8, 20, 10)) - (8000 - math.pi * 16 * 10)) < 0.1


def test_hole_off_center_frame(part):
    # (x,y) must be add_box coordinates: COM shifts away from a (10,6) hole
    part.add_box(40, 20, 10)
    com = part.add_hole(8, 10, 6)["mass_properties"]["center_of_mass_mm"]
    assert com[0] > 20 and com[1] > 10


def test_counterbore_hole(part):
    # clearance Ø5 through 10 mm + Ø10 counterbore 4 mm deep, centred at (20,10).
    # removed = pi*2.5^2*10 + pi*(5^2 - 2.5^2)*4 = 196.35 + 235.62 = 431.97
    part.add_box(40, 20, 10)
    removed = math.pi * 2.5 ** 2 * 10 + math.pi * (5 ** 2 - 2.5 ** 2) * 4
    assert abs(vol(part.add_counterbore_hole(5, 10, 4, 20, 10)) - (8000 - removed)) < 0.5


def test_counterbore_diameter_order_raises(part):
    # counterbore diameter must exceed the clearance diameter
    part.add_box(40, 20, 10)
    with pytest.raises(SolidWorksError):
        part.add_counterbore_hole(10, 5, 4, 20, 10)


def test_hole_on_x_face(part):
    # +X face at x=40 (20x10); centre (40,10,5); hole runs through the 40 mm length
    part.add_box(40, 20, 10)
    r = part.add_hole_on_face(8, "+x", 40, 10, 5)
    assert abs(vol(r) - (8000 - math.pi * 16 * 40)) < 0.1


def test_hole_on_y_face(part):
    # +Y face at y=20 (40x10); centre (20,20,5); hole runs through the 20 mm width
    part.add_box(40, 20, 10)
    r = part.add_hole_on_face(8, "+y", 20, 20, 5)
    assert abs(vol(r) - (8000 - math.pi * 16 * 20)) < 0.1


def test_hole_on_face_off_face_raises(part):
    # Fail-fast: a point 5 mm off the +X face must error, not be silently
    # projected onto it (x=35 instead of the on-face x=40).
    part.add_box(40, 20, 10)
    with pytest.raises(SolidWorksError):
        part.add_hole_on_face(8, "+x", 35, 10, 5)


def test_cut_profile_blind(part):
    part.add_box(40, 20, 10)
    pts = [[10, 5], [30, 5], [30, 15], [10, 15]]  # 20x10 pocket
    assert abs(vol(part.cut_profile(pts, 4)) - (8000 - 200 * 4)) < 0.1


def test_cut_profile_through(part):
    part.add_box(40, 20, 10)
    pts = [[10, 5], [30, 5], [30, 15], [10, 15]]
    assert abs(vol(part.cut_profile(pts, None)) - (8000 - 200 * 10)) < 0.1


def test_cut_profile_on_side_face(part):
    # 10(y) x 6(z) pocket on the +X face (x=40), 5 mm deep
    part.add_box(40, 20, 10)
    pts = [[40, 5, 2], [40, 15, 2], [40, 15, 8], [40, 5, 8]]
    r = part.cut_profile_on_face(pts, "+x", 5)
    assert abs(vol(r) - (8000 - 10 * 6 * 5)) < 0.1


def test_cut_profile_on_face_off_face_raises(part):
    # Fail-fast: one vertex 2 mm off the +X face (x=38) must error, not be
    # silently projected onto the face.
    part.add_box(40, 20, 10)
    pts = [[40, 5, 2], [40, 15, 2], [38, 15, 8], [40, 5, 8]]
    with pytest.raises(SolidWorksError):
        part.cut_profile_on_face(pts, "+x", 5)


def test_cut_slot_blind(part):
    # L=20 (centre-to-centre), W=10 obround at (20,10), 5 mm deep.
    # area = L*W + pi*(W/2)^2 = 200 + 25*pi
    part.add_box(40, 20, 10)
    area = 20 * 10 + math.pi * 5 ** 2
    assert abs(vol(part.cut_slot(20, 10, 20, 10, 0, 5)) - (8000 - area * 5)) < 0.5


def test_cut_slot_through(part):
    part.add_box(40, 20, 10)
    area = 20 * 10 + math.pi * 5 ** 2
    assert abs(vol(part.cut_slot(20, 10, 20, 10, 0, None)) - (8000 - area * 10)) < 1.0


def test_cut_slot_angled_same_volume(part):
    # A 90-degree slot fits the 20-wide plate and removes the same volume.
    part.add_box(40, 20, 10)
    area = 10 * 8 + math.pi * 4 ** 2
    assert abs(vol(part.cut_slot(10, 8, 20, 10, 90, 5)) - (8000 - area * 5)) < 0.5


def test_cut_slot_angled_through(part):
    # 45-degree slot cut THROUGH the plate; slot area is rotation-invariant
    part.add_box(40, 20, 10)
    area = 8 * 6 + math.pi * 3 ** 2
    assert abs(vol(part.cut_slot(8, 6, 20, 10, 45, None)) - (8000 - area * 10)) < 1.0


def test_fillet_all_edges(part):
    part.add_box(40, 20, 10)
    r = part.add_fillet(2)
    assert r["edges_filleted"] == 12 and vol(r) < 8000


def test_fillet_one_axis(part):
    part.add_box(40, 20, 10)
    assert part.add_fillet(2, edges="z")["edges_filleted"] == 4


def test_a_pocket_with_a_bad_depth_leaves_no_sketch_behind(part):
    part.add_box(40, 20, 10)
    history = part.list_features()["features"]

    with pytest.raises(SolidWorksError, match="depth must be > 0"):
        part.cut_profile([[5, 5], [15, 5], [15, 15], [5, 15]], -1)

    assert part.list_features()["features"] == history, "the refused pocket left its sketch in the tree"


def test_fillet_the_outline_of_a_face_but_not_its_holes(part):
    # the hole is far from the edges, so rounding the outline removes the same
    # volume with or without it; rounding its rim too would remove more
    part.add_box(40, 20, 10)
    plain = part.add_fillet(1, edges="+z:outline")
    assert plain["edges_filleted"] == 4
    part.close_part()
    part.new_part()
    part.add_box(40, 20, 10)
    part.add_hole(6, 10, 12)

    holed = part.add_fillet(1, edges="+z:outline")

    assert holed["edges_filleted"] == 4, "the hole's rim was taken for the outline too"
    assert abs(vol(holed) - (vol(plain) - math.pi * 3 ** 2 * 10)) < 0.01, "the hole's rim got rounded"


def test_a_hole_face_gives_its_axis_radius_and_centre(part):
    part.add_box(40, 20, 10)
    part.add_hole(6, 10, 12)

    holes = [f["cylinder"] for f in part.list_faces()["faces"] if "cylinder" in f]

    assert len(holes) == 1, holes
    assert holes[0]["radius_mm"] == pytest.approx(3)
    assert [abs(a) for a in holes[0]["axis"]] == pytest.approx([0, 0, 1])
    assert holes[0]["point_mm"] == pytest.approx([10, 12, 5], abs=1e-4), "a hole circle must be readable off its faces"


def test_an_edge_index_out_of_range_names_the_valid_ones(part):
    # an agent picks indices from list_edges; a stale one must say which exist
    part.add_box(40, 20, 10)
    with pytest.raises(SolidWorksError, match=r"Edge index 12 is out of range \(0\.\.11\)"):
        part.add_fillet(2, edges="12")


def test_chamfer(part):
    part.add_box(40, 20, 10)
    assert vol(part.add_chamfer(2)) < 8000


@pytest.mark.parametrize("face", ["-z", "+z"])
def test_a_chamfer_at_60_degrees_leaves_the_named_face(part, face):
    """Only 45 degrees could be had; an underside edge prints without support
    at 60. Round the rim of a Ø40 x 10 disc, 2 mm in along the named face
    and 2 tan 60 down the side: a ring of that triangle, by Pappus. The
    distance on the side instead would remove 410.1, not 420.8."""
    part.add_disc(40, 10)
    before = vol(part.get_mass_properties())
    a, b = 2, 2 * math.tan(math.radians(60))
    chamfered = part.add_chamfer(2, edges=f"{face}:outline", angle_deg=60, from_face=face)
    removed = before - vol(chamfered)
    assert removed == pytest.approx(math.pi * (20 - a / 3) * a * b, rel=1e-3), (
        f"the 2 mm did not run along the {face} face: {removed:.1f} mm3 removed")


def test_a_part_keeps_its_colour_after_saving(part, tmp_path):
    part.add_box(40, 20, 10)
    assert part.set_appearance(rgb=[200, 210, 220])["rgb"] == [200, 210, 220]
    path = part.save_part(str(tmp_path / "coloured.sldprt"))["path"]
    part.close_part()
    part.open_part(path)
    assert [round(c * 255) for c in part._model.MaterialPropertyValues[:3]] == [200, 210, 220]


def test_a_chamfer_at_another_angle_needs_the_face_it_leaves(part):
    part.add_disc(40, 10)
    with pytest.raises(SolidWorksError, match="needs from_face"):
        part.add_chamfer(2, edges="-z:outline", angle_deg=60)


def test_shell_open(part):
    part.add_box(40, 20, 10)
    assert abs(vol(part.add_shell(2, "+z")) - (8000 - 36 * 16 * 8)) < 0.1


def test_a_shell_opens_several_faces_by_direction_or_index(part):
    """A body whose openings were cut first got walls on every cut edge; a
    shell opening the top and a side at once avoids that. Open at +z and
    +x, the cavity runs out at both: 38 x 16 x 8."""
    part.add_box(40, 20, 10)
    [side] = [f["index"] for f in part.list_faces()["faces"] if f.get("normal") == pytest.approx([1, 0, 0])]
    shell = part.add_shell(2, ["+z", f"#{side}"])
    assert vol(shell) == pytest.approx(8000 - 38 * 16 * 8, abs=0.1), "the shell did not open both faces"


def test_linear_pattern(part):
    part.add_box(40, 20, 10)
    part.add_hole(8, 10, 10)
    r = part.add_linear_pattern(3, 10, "+x")
    assert abs(vol(r) - (8000 - 3 * math.pi * 16 * 10)) < 0.1


def test_circular_pattern(part):
    part.add_box(40, 40, 10)
    part.add_hole(8, 20, 20, name="CenterHole")
    part.add_hole(6, 10, 20, name="BoltHole")
    r = part.add_circular_pattern(4, 20, 20)
    expected = 40 * 40 * 10 - math.pi * 16 * 10 - 4 * math.pi * 9 * 10
    assert abs(vol(r) - expected) < 0.1


def test_equation(part):
    part.add_box(40, 20, 10)
    assert abs(vol(part.set_equation('"D1@BlockExtrude" = 2 * 12.5')) - 20000) < 0.01


def test_material(part):
    part.add_box(40, 20, 10)
    r = part.set_material("6061 Alloy")
    assert abs(r["mass_properties"]["density_kg_m3"] - 2700) < 50


def test_material_bad_name_fails(part):
    part.add_box(40, 20, 10)
    with pytest.raises(Exception):
        part.set_material("Definitely Not A Material 1234")


def test_a_misspelt_material_names_the_close_ones(part):
    """A refused name gives the agent names to choose from, also on a
    SolidWorks in another language, where the database holds its own names."""
    part.add_box(40, 20, 10)
    with pytest.raises(SolidWorksError, match="Close names: .*6061 Alloy"):
        part.set_material("6061 Aloy")


def test_a_material_of_its_own_by_its_density(part, tmp_path):
    # TPU is in none of SolidWorks' libraries. The part shows it by name and
    # keeps it when saved and opened again, while SolidWorks' material
    # folders stay as they were; a second density for the name replaces the first
    part.add_box(10, 10, 10)
    folders = part._sw.GetUserPreferenceStringValue(SW_FILE_LOCATIONS_MATERIALS)
    part.set_material("TPU", density_kg_m3=1100)
    tpu = part.set_material("TPU", density_kg_m3=1210)
    assert tpu["material"] == "TPU" and tpu["mass_properties"]["mass_kg"] == pytest.approx(1.21e-3)
    assert part._sw.GetUserPreferenceStringValue(SW_FILE_LOCATIONS_MATERIALS) == folders, \
        "set_material left SolidWorks' material folders changed"
    saved = part.save_part(str(tmp_path / "tpu_block.sldprt"))["path"]
    part.close_part()
    part.open_part(saved)
    assert part.get_mass_properties()["mass_properties"]["density_kg_m3"] == pytest.approx(1210), \
        "the part lost its TPU density once the material file was gone"


def test_inspect_counts(part):
    part.add_box(40, 20, 10)
    assert part.list_faces()["count"] == 6
    assert part.list_edges()["count"] == 12


def test_a_part_reopened_behind_another_document_can_still_be_cut(part, tmp_path):
    """open_part on a part that is already open returned it without making it
    SolidWorks' active document, and every sketch on it was refused ('refused
    a horizontal relation'), until everything was closed and reopened."""
    part.add_box(40, 20, 10)
    # a name no one has open: SolidWorks opens no second document of a title
    saved = part.save_part(str(tmp_path / "reopened_behind_another.sldprt"))["path"]
    other = part.new_part()["title"]  # now SolidWorks' active document
    try:
        part.open_part(saved)
        pocket = part.cut_profile([[5, 5], [15, 5], [15, 15], [5, 15]], 2)
        assert abs(vol(pocket) - (8000 - 10 * 10 * 2)) < 0.01
    finally:
        part._sw.CloseDoc(other)


@pytest.mark.parametrize("saved", [True, False])
def test_close_part_without_a_current_document_closes_nothing(sw, tmp_path, saved):
    """After close_part there is no current document, yet SolidWorks still shows
    one. It may be a person's or another session's, so it stays open, saved or not."""
    sw.new_part()
    sw.add_box(10, 10, 10)
    if saved:
        sw.save_part(str(tmp_path / "left_open.sldprt"))
    shown = sw.get_status()["current_part"]
    sw.new_part()
    sw.close_part()
    try:
        assert sw.get_status()["current_part"] is None
        with pytest.raises(SolidWorksError, match="no current document"):
            sw.close_part()
        assert shown in [d["title"] for d in sw.list_documents()["documents"]], "another document was closed"

        sw.activate_document(shown)  # the way the error names
        assert sw.close_part()["closed"] == shown
    finally:
        sw._sw.CloseDoc(shown)


def test_status_names_the_server_version(sw):
    from solidworks_mcp import __version__

    assert sw.get_status()["server_version"] == __version__, "a user cannot tell which server version runs"


def test_save_open_roundtrip(part, tmp_path):
    part.add_box(40, 20, 10)
    path = str(tmp_path / "rt.sldprt")
    part.save_part(path)
    part.close_part()
    part.open_part(path)
    assert abs(vol(part.get_mass_properties()) - 8000) < 0.01


def test_export_stl_resolution(part, tmp_path):
    # a curved part tessellates finer at 'fine' -> more triangles -> bigger STL file
    part.add_disc(40, 10)
    coarse = part.export(str(tmp_path / "coarse.stl"), quality="coarse")["bytes"]
    fine = part.export(str(tmp_path / "fine.stl"), quality="fine")["bytes"]
    assert fine > coarse


def test_an_stl_keeps_the_parts_coordinates(part, tmp_path):
    """SolidWorks moved an STL into positive space: a part measured back from
    its STL was off by the shift. A Ø40 disc centred on the origin, 10 thick."""
    from solidworks_mcp.constants import SW_TOGGLE_STL_DONT_TRANSLATE
    from solidworks_mcp.mesh_tools import load_mesh
    setting = part._sw.GetUserPreferenceToggle(SW_TOGGLE_STL_DONT_TRANSLATE)
    part.add_disc(40, 10)
    exported = part.export(str(tmp_path / "disc.stl"))
    xs = [p[0] for triangle in load_mesh(exported["path"]) for p in triangle]
    assert (min(xs), max(xs)) == pytest.approx((-20, 20), abs=1e-3), "the STL was moved off the part's origin"
    assert exported["frame"] == "part"
    assert part._sw.GetUserPreferenceToggle(SW_TOGGLE_STL_DONT_TRANSLATE) == setting, "SolidWorks' own setting changed"


def test_export_restores_stl_prefs(part, tmp_path):
    # the global STL quality pref must be unchanged after an export (save/restore)
    from solidworks_mcp.constants import SW_STL_QUALITY
    before = part._sw.GetUserPreferenceIntegerValue(SW_STL_QUALITY)
    part.add_disc(40, 10)
    part.export(str(tmp_path / "x.stl"), quality="coarse")
    assert part._sw.GetUserPreferenceIntegerValue(SW_STL_QUALITY) == before


# The model axis that points at the viewer in each standard view.
VIEW_FACING_AXES = {"front": [0, 0, 1], "back": [0, 0, -1], "right": [1, 0, 0], "left": [-1, 0, 0],
                    "top": [0, 1, 0], "bottom": [0, -1, 0], "iso": [3 ** -0.5] * 3}


def shown_view(session):
    return binding.wrap(session._model.ActiveView, binding.module().IModelView)


@pytest.mark.parametrize("view", sorted(VIEW_FACING_AXES))
def test_screenshot_looks_from_the_chosen_side(part, tmp_path, view):
    """Checked by the axis that faces the viewer, so a view SolidWorks numbers
    differently from what we assumed shows up."""
    part.add_box(40, 20, 10)
    assert part.screenshot(str(tmp_path / f"{view}.png"), view=view)["bytes"] > 0
    data = binding.wrap(shown_view(part).Orientation3, binding.module().IMathTransform).ArrayData
    facing = [sum(data[col * 3 + row] * VIEW_FACING_AXES[view][col] for col in range(3)) for row in range(3)]
    assert facing == pytest.approx([0, 0, 1], abs=1e-3), f"the '{view}' screenshot looks from another side"


def test_a_screenshot_shows_the_part(part, tmp_path):
    """The view was stilled again for the write: SOLIDWORKS 2024 saved a blank
    picture, all white, 1.2 kB, while the tool reported success. A picture
    with the part on it holds tens of kB."""
    part.add_box(40, 20, 10)
    for view in ("iso", "front"):
        shot = part.screenshot(str(tmp_path / f"{view}.png"), view=view)
        assert shot["bytes"] > 10_000, f"the '{view}' screenshot is blank ({shot['bytes']} bytes)"


def test_a_screenshot_is_the_window_not_a_printed_page(part, tmp_path):
    """SolidWorks can save pictures as a print: a person's setting for that gave
    a 23811 x 16837 picture that took half a minute. Here a print at 1 dpi, 11 x 8."""
    capture, dpi = 6, 9  # swTiffScreenOrPrintCapture, swTiffPrintDPI
    before = {key: part._sw.GetUserPreferenceIntegerValue(key) for key in (capture, dpi)}
    part.add_box(40, 20, 10)
    try:
        part._sw.SetUserPreferenceIntegerValue(capture, 1)
        part._sw.SetUserPreferenceIntegerValue(dpi, 1)
        shot = part.screenshot(str(tmp_path / "shot.png"))
        kept = part._sw.GetUserPreferenceIntegerValue(capture)
    finally:
        for key, value in before.items():
            part._sw.SetUserPreferenceIntegerValue(key, value)
    with open(shot["path"], "rb") as picture:
        width = int.from_bytes(picture.read(20)[16:20], "big")
    assert width > 200, f"the picture is a printed page, {width} pixels wide"
    assert kept == 1, "the person's own setting did not come back"


def test_screenshot_looks_from_any_direction(part, tmp_path):
    # iso looks only from +x+y+z: what sits underneath, behind, needs another corner
    part.add_box(40, 20, 10)
    below = [-1, 1, -1]
    assert part.screenshot(str(tmp_path / "below.png"), from_dir=below)["bytes"] > 0
    data = binding.wrap(shown_view(part).Orientation3, binding.module().IMathTransform).ArrayData
    unit = [c / 3 ** 0.5 for c in below]
    facing = [sum(data[col * 3 + row] * unit[col] for col in range(3)) for row in range(3)]
    assert facing == pytest.approx([0, 0, 1], abs=1e-3), "the screenshot does not look from -x, +y, -z"


def test_screenshot_zooms_onto_a_detail(part, tmp_path):
    # a 4 x 2 mm region of the 40 x 20 mm front fills the image: about 10 times larger
    part.add_box(40, 20, 10)
    part.screenshot(str(tmp_path / "whole.png"), view="front")
    whole = shown_view(part).Scale2
    part.screenshot(str(tmp_path / "detail.png"), view="front", zoom_mm=[[0, 0, 10], [4, 2, 10]])
    assert shown_view(part).Scale2 > 5 * whole, "the zoomed screenshot shows the whole part"


def on_screen(session, point_mm):
    """Where a model point lands in the view, in SolidWorks' screen coordinates."""
    import pythoncom
    import win32com.client
    mod = binding.module()
    xform = binding.wrap(shown_view(session).Transform, mod.IMathTransform)
    mathutil = binding.wrap(session._sw.GetMathUtility(), mod.IMathUtility)
    coords = win32com.client.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, [c / 1000 for c in point_mm])
    point = binding.wrap(mathutil.CreatePoint(coords), mod.IMathPoint)
    return list(binding.wrap(point.MultiplyTransform(xform), mod.IMathPoint).ArrayData)[:2]


def test_screenshot_zooms_onto_the_region_from_every_side(part, tmp_path):
    # ViewZoomTo2 reads its corners along the screen's axes, which are x, y, z
    # only in the front view: elsewhere the region landed off screen and the
    # picture showed something else, or only the background
    part.add_box(40, 20, 10)
    region, centre = [[26, 11, 0], [34, 19, 10]], [30, 15, 5]
    part.screenshot(str(tmp_path / "front.png"), view="front", zoom_mm=region)
    middle = on_screen(part, centre)
    off = {}
    for view in ("back", "left", "right", "top", "bottom", "iso"):
        part.screenshot(str(tmp_path / f"{view}.png"), view=view, zoom_mm=region)
        landed = on_screen(part, centre)
        if math.dist(landed, middle) > 1:
            off[view] = [round(c) for c in landed]
    assert not off, f"the zoomed region is not in the middle of the picture ({middle}) in these views: {off}"


def test_screenshot_leaves_the_planes_out(part, tmp_path, monkeypatch):
    """At the moment of the picture SolidWorks' View > Planes is off, unless
    show_planes asks for it, and the part's own setting comes back afterwards.
    (The pictures themselves are no proof: shown planes render differently
    from shot to shot.)"""
    part.add_box(40, 20, 10)
    part.add_plane("front", offset_mm=5)
    extension = binding.wrap(part._model.Extension, binding.module().IModelDocExtension)
    extension.SetUserPreferenceToggle(SW_TOGGLE_DISPLAY_PLANES, 0, True)  # planes on, as a person may have them
    at_capture, take = [], part._take_screenshot

    def watched(*args):
        at_capture.append(extension.GetUserPreferenceToggle(SW_TOGGLE_DISPLAY_PLANES, 0))
        return take(*args)

    monkeypatch.setattr(part, "_take_screenshot", watched)
    part.screenshot(str(tmp_path / "plain.png"))
    part.screenshot(str(tmp_path / "planes.png"), show_planes=True)
    assert at_capture == [False, True], "planes should be hidden in the picture unless asked for"
    assert extension.GetUserPreferenceToggle(SW_TOGGLE_DISPLAY_PLANES, 0) is True, "the part's setting changed"


# --- fully defined sketches: the returned dimensions drive the geometry --------
# The part fixture already fails any test whose sketches are under-defined; these
# prove the dimensions are the right ones: changing one gives the volume a hand
# calculation predicts for exactly that change.

def test_box_width_and_height_are_dimensions(part):
    dims = part.add_box(40, 20, 10)["dimensions"]
    assert abs(vol(part.set_dimension(dims["width"], 50)) - 50 * 20 * 10) < 0.01, "'width' does not drive the width"
    assert abs(vol(part.set_dimension(dims["height"], 30)) - 50 * 30 * 10) < 0.01, "'height' does not drive the height"


def test_hole_diameter_and_position_are_dimensions(part):
    part.add_box(40, 20, 10)
    hole = part.add_hole(8, 20, 10)
    assert hole["fully_defined"] is True
    got = vol(part.set_dimension(hole["dimensions"]["diameter"], 10))
    assert abs(got - (8000 - math.pi * 25 * 10)) < 0.1, "'diameter' does not drive the hole size"
    com = part.set_dimension(hole["dimensions"]["x"], 10)["mass_properties"]["center_of_mass_mm"]
    assert com[0] > 20, "moving the hole to x=10 must shift the material's centre of mass to +x"


def test_profile_gets_one_dimension_per_distinct_edge_position(part):
    # L-bracket 1800 mm^2: vertical walls at x=60 and x=20, horizontal at y=20
    # and y=50 (x=0 and y=0 sit on the origin). Moving the x=60 wall to 70 adds
    # 10 x 20 mm^2 of profile.
    result = part.add_extruded_profile([[0, 0], [60, 0], [60, 20], [20, 20], [20, 50], [0, 50]], 10)
    dims = result["dimensions"]
    assert set(dims) == {"x1", "x3", "y2", "y4", "depth"}, f"unexpected dimensions {sorted(dims)}"
    assert abs(vol(part.set_dimension(dims["x1"], 70)) - 20000) < 0.01, "'x1' does not move the x=60 wall"


def test_cylinder_radius_is_a_dimension(part):
    dims = part.add_cylinder(20, 20)["dimensions"]
    assert abs(vol(part.set_dimension(dims["radius"], 15)) - math.pi * 225 * 20) < 0.1, "'radius' does not drive the radius"


def test_cone_top_radius_is_a_dimension(part):
    dims = part.add_cone(20, 10, 20)["dimensions"]
    rb, rt, h = 10, 7.5, 20
    expected = math.pi * h / 3 * (rb * rb + rb * rt + rt * rt)
    assert abs(vol(part.set_dimension(dims["top_radius"], 7.5)) - expected) < 0.1, "'top_radius' does not drive the top"


def test_revolved_ring_outer_radius_is_a_dimension(part):
    dims = part.add_revolved_profile([[5, 0], [10, 0], [10, 2], [5, 2]])["dimensions"]
    assert abs(vol(part.set_dimension(dims["x1"], 12)) - math.pi * (12 ** 2 - 5 ** 2) * 2) < 0.1, "'x1' does not drive the outer radius"


def test_slot_width_is_a_dimension(part):
    part.add_box(40, 20, 10)
    dims = part.cut_slot(20, 10, 20, 10, 0, 5)["dimensions"]
    area = 20 * 8 + math.pi * 4 ** 2
    assert abs(vol(part.set_dimension(dims["width"], 8)) - (8000 - area * 5)) < 0.5, "'width' does not drive the slot width"


def test_counterbore_diameter_is_a_dimension(part):
    part.add_box(40, 20, 10)
    dims = part.add_counterbore_hole(5, 10, 4, 20, 10)["dimensions"]
    removed = math.pi * 2.5 ** 2 * 10 + math.pi * (6 ** 2 - 2.5 ** 2) * 4
    assert abs(vol(part.set_dimension(dims["cbore_diameter"], 12)) - (8000 - removed)) < 0.5, "'cbore_diameter' does not drive the pocket"


def test_hole_on_face_diameter_is_a_dimension(part):
    part.add_box(40, 20, 10)
    dims = part.add_hole_on_face(8, "+x", 40, 10, 5)["dimensions"]
    assert abs(vol(part.set_dimension(dims["diameter"], 6)) - (8000 - math.pi * 9 * 40)) < 0.1, "'diameter' does not drive the hole size"


def test_loft_profile_height_is_a_dimension(part):
    # the 40 -> 20 square prismatoid scales linearly with its height: 28000 at 30
    sq_a = [[-20, -20], [20, -20], [20, 20], [-20, 20]]
    sq_b = [[-10, -10], [10, -10], [10, 10], [-10, 10]]
    dims = part.add_lofted_solid([sq_a, sq_b], [0, 30])["dimensions"]
    assert abs(vol(part.set_dimension(dims["profile1_height"], 60)) - 56000) < 2.0, "'profile1_height' does not move the top profile"


def test_global_variable_drives_a_sketch_dimension(part):
    # the guide's recipe: one number, several dimensions
    dims = part.add_box(40, 20, 10)["dimensions"]
    part.set_equation('"W" = 50')
    got = vol(part.set_equation(f'"{dims["width"]}" = "W"'))
    assert abs(got - 50 * 20 * 10) < 0.01, "the global variable does not drive the box width"


def test_profile_with_many_points_is_fixed_not_dimensioned(part):
    # 64 points (a mesh-like outline, past MAX_DIMENSIONED_VERTICES): dimensioning
    # it would take seconds per point and nobody edits that; it must be frozen,
    # yet fully defined
    n, r = 64, 10.0
    ring = [[r * math.cos(2 * math.pi * k / n), r * math.sin(2 * math.pi * k / n)] for k in range(n)]
    result = part.add_extruded_profile(ring, 5)
    assert result["fully_defined"] is True
    assert set(result["dimensions"]) == {"depth"}
    assert abs(vol(result) - n / 2 * r * r * math.sin(2 * math.pi / n) * 5) < 0.01


# --- faces found by their point; blind holes and bosses on any face ------------
# '+z' used to mean the OUTERMOST +z face only (':inner' the innermost), so a
# pocket floor or a step in between could not be sketched on.

def test_hole_on_a_pocket_floor_is_found_by_its_point(part):
    # 20x10 pocket 4 deep: its floor is the +z face at z=6, not the top at z=10
    part.add_box(40, 20, 10)
    part.cut_profile([[10, 5], [30, 5], [30, 15], [10, 15]], 4)
    got = vol(part.add_hole_on_face(4, "+z", 20, 10, 6))
    assert abs(got - (8000 - 800 - math.pi * 4 * 6)) < 0.1, "the hole was not drilled from the pocket floor"


def test_face_between_the_outermost_and_innermost_is_found_by_its_point(part):
    # three +z levels: z=10 (x 20..40), z=7 (x 10..20), z=4 (x 0..10)
    part.add_box(40, 20, 10)
    part.cut_profile([[0, 0], [20, 0], [20, 20], [0, 20]], 3)
    part.cut_profile([[0, 0], [10, 0], [10, 20], [0, 20]], 6)
    before = vol(part.get_mass_properties())
    got = vol(part.add_hole_on_face(4, "+z", 15, 10, 7))
    assert abs(before - got - math.pi * 4 * 7) < 0.1, "the hole was not drilled from the middle step"


def test_point_on_no_face_facing_that_way_still_raises(part):
    part.add_box(40, 20, 10)
    with pytest.raises(SolidWorksError):
        part.add_hole_on_face(4, "+z", 20, 10, 8)


def test_blind_hole_on_a_side_face(part):
    part.add_box(40, 20, 10)
    hole = part.add_hole_on_face(6, "+x", 40, 10, 5, depth_mm=4)
    assert abs(vol(hole) - (8000 - math.pi * 9 * 4)) < 0.1
    assert set(hole["dimensions"]) == {"diameter", "x", "y", "depth"}
    got = vol(part.set_dimension(hole["dimensions"]["depth"], 8))
    assert abs(got - (8000 - math.pi * 9 * 8)) < 0.1, "'depth' does not drive the blind hole"


def test_profile_boss_on_the_top_face(part):
    part.add_box(40, 20, 10)
    boss = part.add_extruded_profile_on_face([[10, 5, 10], [30, 5, 10], [30, 15, 10], [10, 15, 10]], "+z", 5)
    assert abs(vol(boss) - (8000 + 200 * 5)) < 0.1
    assert abs(boss["mass_properties"]["bounding_box_mm"]["max_mm"][2] - 15) < 1e-6, "the boss must grow out of the face"


def test_round_boss_on_a_side_face(part):
    part.add_box(40, 20, 10)
    boss = part.add_boss_on_face(8, "+x", 40, 10, 5, 6)
    assert abs(vol(boss) - (8000 + math.pi * 16 * 6)) < 0.1
    assert abs(boss["mass_properties"]["bounding_box_mm"]["max_mm"][0] - 46) < 1e-6, "the boss must grow out of the face"
    assert set(boss["dimensions"]) == {"diameter", "x", "y", "height"}


def test_standoff_is_a_boss_with_a_blind_hole_in_its_top(part):
    # a PCB standoff: 8 mm boss 6 high, then a 4 mm insert hole 5 deep in its top
    part.add_box(40, 20, 10)
    part.add_boss_on_face(8, "+z", 20, 10, 10, 6)
    got = vol(part.add_hole_on_face(4, "+z", 20, 10, 16, depth_mm=5))
    assert abs(got - (8000 + math.pi * 16 * 6 - math.pi * 4 * 5)) < 0.1


def test_list_dimensions_names_every_dimension_with_its_value(part):
    part.add_box(40, 20, 10)
    hole = part.add_hole(8, 20, 10)
    listed = {d["name"]: d for d in part.list_dimensions()["dimensions"]}
    for name, value in ((hole["dimensions"]["diameter"], 8), (hole["dimensions"]["x"], 20),
                        (hole["dimensions"]["y"], 10), ("D1@BlockExtrude", 10)):
        assert name in listed, f"{name} is missing from list_dimensions"
        assert abs(listed[name]["value"] - value) < 1e-6 and listed[name]["unit"] == "mm"
    assert all(d["driving"] for d in listed.values())


# --- Hole Wizard: SolidWorks' own ISO tables ------------------------------------
# A 40 x 20 x 10 block, holes from its top face at (20, 10). Clearances follow
# ISO 273, tap drills ISO 2306; counterbore/countersink sizes are SolidWorks'
# ISO tables for socket head (ISO 4762) and countersunk (ISO 10642) screws.

def _drill_point(d):
    """Volume of a 118 degree drill point of diameter d."""
    r = d / 2
    return math.pi * r * r * (r / math.tan(math.radians(59))) / 3


@pytest.mark.parametrize("fit,d", [("close", 3.2), ("normal", 3.4), ("loose", 3.6)])
def test_wizard_clearance_hole_follows_iso_273(part, fit, d):
    part.add_box(40, 20, 10)
    hole = part.add_hole_wizard("clearance", "M3", "+z", 20, 10, 10, fit=fit)
    assert hole["hole"]["diameter_mm"] == pytest.approx(d), f"an ISO 273 {fit} M3 clearance hole is Ø{d}"
    assert abs(8000 - vol(hole) - math.pi * (d / 2) ** 2 * 10) < 0.01


def test_wizard_blind_clearance_hole_ends_in_a_drill_point(part):
    part.add_box(40, 20, 10)
    got = vol(part.add_hole_wizard("clearance", "M3", "+z", 20, 10, 10, depth_mm=6))
    assert abs(8000 - got - (math.pi * 1.7 ** 2 * 6 + _drill_point(3.4))) < 0.01


def test_wizard_counterbore_for_a_socket_head_screw(part):
    part.add_box(40, 20, 10)
    hole = part.add_hole_wizard("counterbore", "M3", "+z", 20, 10, 10)
    info = hole["hole"]
    assert (info["diameter_mm"], info["cbore_diameter_mm"], info["cbore_depth_mm"]) == pytest.approx((3.4, 6.5, 3.4))
    removed = math.pi * 1.7 ** 2 * 10 + math.pi * (3.25 ** 2 - 1.7 ** 2) * 3.4
    assert abs(8000 - vol(hole) - removed) < 0.01


def test_wizard_blind_counterbore(part):
    # blind depth counts from the surface, the counterbore included
    part.add_box(40, 20, 10)
    got = vol(part.add_hole_wizard("counterbore", "M3", "+z", 20, 10, 10, depth_mm=6))
    removed = math.pi * 3.25 ** 2 * 3.4 + math.pi * 1.7 ** 2 * (6 - 3.4) + _drill_point(3.4)
    assert abs(8000 - got - removed) < 0.01


def test_wizard_countersink_for_a_countersunk_screw(part):
    part.add_box(40, 20, 10)
    hole = part.add_hole_wizard("countersink", "M3", "+z", 20, 10, 10)
    info = hole["hole"]
    assert (info["csink_diameter_mm"], info["csink_angle_deg"]) == pytest.approx((6.72, 90.0))
    h = (6.72 - 3.4) / 2  # a 90 degree countersink is as deep as it is wide per side
    cone = math.pi * h / 3 * (3.36 ** 2 + 3.36 * 1.7 + 1.7 ** 2) - math.pi * 1.7 ** 2 * h
    assert abs(8000 - vol(hole) - (math.pi * 1.7 ** 2 * 10 + cone)) < 0.01


def test_wizard_tapped_hole_uses_the_iso_tap_drill(part):
    part.add_box(40, 20, 10)
    hole = part.add_hole_wizard("tapped", "M3", "+z", 20, 10, 10, depth_mm=8)
    info = hole["hole"]
    assert (info["tap_drill_diameter_mm"], info["thread_depth_mm"]) == pytest.approx((2.5, 6.0))
    assert info["cosmetic_thread"] is True
    assert abs(8000 - vol(hole) - (math.pi * 1.25 ** 2 * 8 + _drill_point(2.5))) < 0.01


def test_wizard_tapped_hole_with_a_modeled_thread(part):
    # printable: the hole is drilled at the ISO basic minor diameter and the
    # Thread feature cuts the bolt's tooth over the standard thread depth (2D)
    part.add_box(40, 20, 10)
    hole = part.add_hole_wizard("tapped", "M3", "+z", 20, 10, 10, depth_mm=8, thread="modeled")
    d1 = 3 - 1.0825318 * 0.5
    assert hole["thread"]["size"] == "M3x0.5" and hole["thread"]["length_mm"] == pytest.approx(6.0)
    expected = math.pi * (d1 / 2) ** 2 * 8 + _drill_point(d1) + 6 * _iso_groove_mm3_per_mm(3, 0.5, 0.375, 0.0625)
    assert abs(8000 - vol(hole) - expected) < 0.002 * expected


def test_wizard_through_tapped_hole_with_a_modeled_thread_runs_all_the_way(part):
    part.add_box(40, 20, 10)
    hole = part.add_hole_wizard("tapped", "M4", "+z", 20, 10, 10, thread="modeled")
    d1 = 4 - 1.0825318 * 0.7
    assert hole["thread"]["length_mm"] == pytest.approx(10.0), "a through tapped hole is threaded all the way"
    expected = math.pi * (d1 / 2) ** 2 * 10 + 10 * _iso_groove_mm3_per_mm(4, 0.7, 0.525, 0.0875)
    # The groove matches ISO exactly per mm, but the Thread feature's ends vary
    # by up to ~0.5 mm^3 (measured: -0.34 where it runs out of a 10 mm plate).
    # A thread one turn short would miss 1.3 mm^3, so this still catches that.
    assert abs(8000 - vol(hole) - expected) < 0.6, "the thread does not run the full 10 mm through the plate"


def test_wizard_hole_lands_exactly_and_its_position_is_a_dimension(part):
    # SolidWorks places a wizard hole where the face is picked, some 0.04 mm
    # off; the tool pins the position sketch to the exact point
    part.add_box(40, 20, 10)
    hole = part.add_hole_wizard("clearance", "M3", "+z", 20, 14, 10)
    assert hole["fully_defined"] is True
    assert part._circular_edges_at(20, 14, 10), "the hole edge is not centred on (20, 14): it landed off the point"
    com = part.set_dimension(hole["dimensions"]["x"], 30)["mass_properties"]["center_of_mass_mm"]
    assert com[0] < 20, "moving the hole to x=30 must shift the centre of mass to -x"


def test_wizard_rejects_a_size_it_does_not_know(part):
    part.add_box(40, 20, 10)
    with pytest.raises(SolidWorksError, match="M3.3"):
        part.add_hole_wizard("clearance", "M3.3", "+z", 20, 10, 10)


def test_wizard_refuses_a_point_over_an_existing_countersink(part):
    # the face lies at the point's height, but the point falls into the first
    # hole's countersink (2.5 mm out: past the 1.7 bore, within the 3.36 rim):
    # the wizard then picked the cone there and failed with "has no position
    # sketch to define"
    part.add_box(40, 20, 10)
    part.add_hole_wizard("countersink", "M3", "+z", 20, 10, 10)
    before = part.list_features()["count"]
    with pytest.raises(SolidWorksError, match=r"not on the \+z face"):
        part.add_hole_wizard("countersink", "M3", "+z", 22.5, 10, 10)
    assert part.list_features()["count"] == before, "a refused hole must leave the part as it was"


def test_wizard_hole_lands_on_its_face_whatever_the_view(part):
    # an L, 20 deep: the low +y step at y = 10 sits behind the -x face as seen
    # from the left. The wizard's face was picked on screen, so in this view
    # (a screenshot leaves one behind) it hit that -x face instead
    part.add_extruded_profile([[0, 0], [40, 0], [40, 10], [10, 10], [10, 20], [0, 20]], 20)
    part._model.ShowNamedView2("", VIEWS["left"])
    hole = part.add_hole_wizard("clearance", "M3", "+y", 25, 10, 10)
    assert hole["fully_defined"] is True
    assert part._circular_edges_at(25, 10, 10), "the hole went into the face seen first in the view, not +y at (25, 10, 10)"


def test_wizard_hole_on_either_of_two_top_faces_at_one_height(part):
    # a 5 deep slot right across splits the top into two faces at z = 10; the
    # point decides which one, so neither may be refused as off the face
    part.add_box(40, 20, 10)
    part.cut_profile([[18, 0], [22, 0], [22, 20], [18, 20]], 5)
    for x in (8, 32):
        hole = part.add_hole_wizard("clearance", "M3", "+z", x, 10, 10)
        assert hole["fully_defined"] is True, f"the hole at x={x} did not land on its top face"


# --- compare the part with a reference mesh --------------------------------------

def _box_stl(path, x0, y0, z0, w, h, d):
    """A binary STL of a w x h x d box with its corner at (x0, y0, z0)."""
    import struct
    v = [(x0 + dx * w, y0 + dy * h, z0 + dz * d) for dx, dy, dz in
         ((0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0), (0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1))]
    faces = [(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4),
             (1, 2, 6), (1, 6, 5), (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7)]
    with open(path, "wb") as f:
        f.write(b"\0" * 80 + struct.pack("<I", len(faces)))
        for face in faces:
            f.write(struct.pack("<12fH", 0, 0, 0, *[c for i in face for c in v[i]], 0))
    return str(path)


def test_part_matching_its_reference_mesh_shows_no_difference(part, tmp_path):
    # the part is measured in its own frame: SolidWorks' STL shift to positive
    # space would show up here as a 5 mm extent difference
    part.add_extruded_profile([[-5, -5], [35, -5], [35, 15], [-5, 15]], 10)
    result = part.compare_with_mesh(_box_stl(tmp_path / "ref.stl", -5, -5, 0, 40, 20, 10), "z", [2, 8])
    assert result["worst_extent_diff_mm"] < 1e-3 and result["worst_area_diff_mm2"] < 1e-3


def test_compare_shows_a_missing_pocket_as_an_area_difference(part, tmp_path):
    part.add_box(40, 20, 10)
    part.cut_profile([[10, 5], [30, 5], [30, 15], [10, 15]], 4)  # a 20 x 10 pocket, floor at z=6
    result = part.compare_with_mesh(_box_stl(tmp_path / "ref.stl", 0, 0, 0, 40, 20, 10), "z", [3, 8])
    low, high = result["sections"]
    assert low["pairs"][0]["area_diff_mm2"] == pytest.approx(0, abs=1e-3), "below the pocket the part is solid"
    assert high["unmatched_part"] == 1, "the pocket is a loop the reference does not have"


def test_compare_moves_the_mesh_by_the_offset(part, tmp_path):
    part.add_box(40, 20, 10)
    shifted = _box_stl(tmp_path / "ref.stl", 100, 0, 0, 40, 20, 10)
    assert part.compare_with_mesh(shifted, "z", [5])["worst_extent_diff_mm"] == pytest.approx(100, abs=1e-3)
    assert part.compare_with_mesh(shifted, "z", [5], offset_mm=[-100, 0, 0])["worst_extent_diff_mm"] < 1e-3
