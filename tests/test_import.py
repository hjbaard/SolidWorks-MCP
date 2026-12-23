"""Opening STEP and Parasolid files as parts to build on.

A supplier's model has no history, but every tool must work on the imported
body. Marked `solidworks` where SolidWorks is needed. Volumes in mm^3.
"""

import math

from types import SimpleNamespace

import pytest

from solidworks_mcp import binding
from solidworks_mcp.constants import SW_DOC_PART, SW_TOGGLE_3D_INTERCONNECT
from solidworks_mcp.errors import SolidWorksError
from solidworks_mcp.session import SolidWorksSession

BLOCK_WITH_HOLE = 8000 - math.pi * 3 ** 2 * 10  # 40 x 20 x 10 with a Ø6 through hole
SIDE_HOLE = math.pi * 2 ** 2 * 5                 # Ø4 x 5 blind


def vol(result):
    return result["mass_properties"]["volume_mm3"]


def test_open_part_names_the_formats_it_takes(tmp_path):
    drawing = tmp_path / "bracket.dxf"
    drawing.write_text("not a part")

    with pytest.raises(SolidWorksError, match="step"):
        SolidWorksSession().open_part(str(drawing))  # refused before SolidWorks is needed


@pytest.mark.parametrize("tool", ["open_part", "open_assembly"])
def test_a_large_import_is_refused_unless_asked_for(tmp_path, tool):
    """A 77 MB STEP ran past the 2 minutes a call may take; SolidWorks stayed
    busy and showed 'Failed to open file' popups to the user."""
    board = tmp_path / "board.step"
    with open(board, "wb") as f:
        f.truncate(31 * 1024 * 1024)
    with pytest.raises(SolidWorksError, match="31 MB.*allow_large=True"):
        getattr(SolidWorksSession(), tool)(str(board))  # refused before SolidWorks is needed


@pytest.mark.solidworks
@pytest.mark.parametrize("extension", ["step", "x_t", "igs"])
def test_an_imported_part_can_be_built_on(part, tmp_path, extension):
    part.add_box(40, 20, 10)
    part.add_hole(6, 10, 10)
    exported = part.export(str(tmp_path / f"block.{extension}"))["path"]
    part.close_part()
    tolerance = 0.1 if extension == "igs" else 0.01  # IGES brought in 0.02 to 0.03 mm3 too much, 3D Interconnect on or off

    imported = part.open_part(exported)

    assert imported["imported"] and imported["solid_bodies"] == 1, imported
    assert abs(vol(imported) - BLOCK_WITH_HOLE) < tolerance, "the import must report the body it brought in"
    assert len(part.list_features()["features"]) == 1, "an import is one feature without history"
    side_hole = part.add_hole_on_face(4, "+x", 40, 10, 5, depth_mm=5)
    assert abs(vol(side_hole) - (BLOCK_WITH_HOLE - SIDE_HOLE)) < tolerance, "a tool did not work on the imported body"
    assert side_hole["fully_defined"]


def test_open_assembly_names_the_formats_it_takes(tmp_path):
    drawing = tmp_path / "pair.dxf"
    drawing.write_text("not an assembly")

    with pytest.raises(SolidWorksError, match="step"):
        SolidWorksSession().open_assembly(str(drawing))  # refused before SolidWorks is needed


@pytest.mark.solidworks
def test_an_assembly_step_opens_with_its_components_in_place(assembly, blocks, tmp_path):
    assembly.insert_component(blocks["block_a"], 0, 0, 0)
    assembly.insert_component(blocks["block_b"], 100, 0, 0)
    step = assembly.export(str(tmp_path / "pair.step"))["path"]
    assembly.close_part()
    interconnect = assembly._sw.GetUserPreferenceToggle(SW_TOGGLE_3D_INTERCONNECT)

    opened = assembly.open_assembly(step)

    assert opened["imported"] and opened["components"] == 2, opened
    assert assembly._sw.GetUserPreferenceToggle(SW_TOGGLE_3D_INTERCONNECT) == interconnect, (
        "the import switched the user's 3D Interconnect setting and left it switched"
    )
    placed = sorted(c["position_mm"] for c in assembly.list_components()["components"])
    assert placed == [pytest.approx([0, 0, 0], abs=1e-6), pytest.approx([100, 0, 0], abs=1e-6)], (
        f"the components did not keep their places: {placed}"
    )


@pytest.mark.solidworks
def test_open_assembly_refuses_a_part_file_and_closes_it(part, tmp_path):
    part.add_box(40, 20, 10)
    step = part.export(str(tmp_path / "block.step"))["path"]
    documents_before = len(part._sw.GetDocuments() or ())

    with pytest.raises(SolidWorksError, match="holds a single part, not an assembly"):
        part.open_assembly(step)

    assert len(part._sw.GetDocuments() or ()) == documents_before, "the refused import stayed open"


@pytest.mark.solidworks
def test_a_failed_import_closes_what_it_opened(assembly, blocks, tmp_path, monkeypatch):
    """SolidWorks answered a STEP import with error 1, yet left the parts it
    had made open, hidden and unsaved, next to the user's own documents.
    Played here by an import that runs and then reports error 1."""
    assembly.insert_component(blocks["block_a"], 0, 0, 0)
    assembly.insert_component(blocks["block_b"], 100, 0, 0)
    step = assembly.export(str(tmp_path / "pair.step"))["path"]
    assembly.close_part()
    before = {d.GetTitle() for d in assembly._open_documents()}
    load = assembly._load_file

    def load_then_fail(*args):
        load(*args)
        return None, 1

    monkeypatch.setattr(assembly, "_load_file", load_then_fail)
    with pytest.raises(SolidWorksError, match="error 1"):
        assembly.open_assembly(step)
    left = {d.GetTitle() for d in assembly._open_documents()} - before
    assert not left, f"the failed import left documents open: {sorted(left)}"


@pytest.mark.solidworks
def test_an_assembly_step_is_refused_and_leaves_nothing_open(assembly, blocks, tmp_path):
    assembly.insert_component(blocks["block_a"], 0, 0, 0)
    assembly.insert_component(blocks["block_b"], 100, 0, 0)
    step = assembly.export(str(tmp_path / "pair.step"))["path"]
    documents_before = len(assembly._sw.GetDocuments() or ())

    with pytest.raises(SolidWorksError, match="holds an assembly, not a part"):  # the tmp path says 'assembly' too
        assembly.open_part(step)

    assert len(assembly._sw.GetDocuments() or ()) == documents_before, (
        "the refused import left its assembly or component documents open"
    )


class _ImportingSolidWorks:
    """SOLIDWORKS 2019: refuses a part import while 3D Interconnect is on."""

    def __init__(self, interconnect, broken_file=False):
        self.interconnect, self.broken_file, self.tries = interconnect, broken_file, []

    def GetUserPreferenceToggle(self, toggle):
        assert toggle == SW_TOGGLE_3D_INTERCONNECT
        return self.interconnect

    def SetUserPreferenceToggle(self, toggle, value):
        assert toggle == SW_TOGGLE_3D_INTERCONNECT
        self.interconnect = value

    def load(self, _path):
        self.tries.append(self.interconnect)
        return (None, 1) if self.interconnect or self.broken_file else (_ImportedPart(), 0)


class _ImportedPart:
    def GetType(self):
        return SW_DOC_PART


@pytest.fixture
def block_step(tmp_path):
    path = tmp_path / "block.step"
    path.write_text("ISO-10303-21;\n#1=PRODUCT('block','block','',(#2));\n")
    return path


def _import_part(monkeypatch, sw, path):
    session = SolidWorksSession()
    session._mod = SimpleNamespace(IModelDoc2=None)
    monkeypatch.setattr(binding, "wrap", lambda obj, _interface: obj)
    monkeypatch.setattr(session, "_open_documents", lambda: [])
    monkeypatch.setattr(session, "_load_file", lambda _sw, path: sw.load(path))
    return session._import_document(sw, str(path), SW_DOC_PART)


def test_a_part_import_refused_with_3d_interconnect_is_tried_without(monkeypatch, block_step):
    """SOLIDWORKS 2019 refused every part STEP ('error 1, no reason given')
    while 3D Interconnect, on by default, was on."""
    sw = _ImportingSolidWorks(interconnect=True)
    assert _import_part(monkeypatch, sw, block_step) is not None
    assert sw.tries == [True, False]
    assert sw.interconnect is True, "the import left the user's 3D Interconnect setting off"


def test_a_broken_file_fails_after_one_retry_and_keeps_the_setting(monkeypatch, block_step):
    sw = _ImportingSolidWorks(interconnect=True, broken_file=True)
    with pytest.raises(SolidWorksError, match="could not import"):
        _import_part(monkeypatch, sw, block_step)
    assert sw.tries == [True, False] and sw.interconnect is True


def test_a_part_import_is_not_retried_when_3d_interconnect_was_off(monkeypatch, block_step):
    sw = _ImportingSolidWorks(interconnect=False, broken_file=True)
    with pytest.raises(SolidWorksError, match="could not import"):
        _import_part(monkeypatch, sw, block_step)
    assert sw.tries == [False]


@pytest.mark.parametrize("name, text", [
    ("pair.step", "#9=NEXT_ASSEMBLY_USAGE_OCCURRENCE('1','a','a',#5,#6,$);"),
    ("pair.STP", "#9=NEXT_ASSEMBLY_USAGE_OCCURRENCE('1','a','a',#5,#6,$);"),
    ("block.igs", "an IGES file does not say simply whether it holds an assembly"),
])
def test_a_file_that_may_hold_an_assembly_is_loaded_without_3d_interconnect(monkeypatch, tmp_path, name, text):
    """With it on, SOLIDWORKS 2027 opened a modal 'New SOLIDWORKS Document'
    dialog inside LoadFile4 and the call hung until someone clicked."""
    path = tmp_path / name
    path.write_text(text)
    sw = _ImportingSolidWorks(interconnect=True)
    _import_part(monkeypatch, sw, path)
    assert sw.tries == [False], "loaded with 3D Interconnect on: the dialog would block the call"
    assert sw.interconnect is True, "the import left the user's 3D Interconnect setting off"
