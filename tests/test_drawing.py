"""Integration tests for make_drawing: a dimensioned 2D drawing of the part.

Marked `solidworks` -- they need a running SolidWorks (auto-skipped otherwise).
"""

import pytest

from solidworks_mcp import binding
from solidworks_mcp.errors import SolidWorksError

pytestmark = pytest.mark.solidworks


def holed_box(part, tmp_path):
    part.add_box(40, 20, 10)
    part.add_hole(6, 30, 10)
    return part.save_part(str(tmp_path / "holed_box.sldprt"))["path"]


def test_a_drawing_shows_every_model_dimension_once(part, tmp_path):
    """Duplicated in two views, a dimension says twice what one view says."""
    holed_box(part, tmp_path)
    drawing = part.make_drawing(str(tmp_path / "holed_box.pdf"))
    assert drawing["bytes"] > 1000
    assert drawing["dimensions"] == part.list_dimensions()["count"] == 6  # width height depth, hole d x y
    assert len(drawing["views"]) == 4  # front, top, right and isometric


def test_a_drawing_shows_where_a_hole_wizard_hole_is_and_how_large(part, tmp_path):
    """The hole's place and sizes were left out without a word: the drawing
    looked complete, and the hole could not be made from it."""
    part.add_box(40, 20, 10)
    part.add_hole_wizard("counterbore", "M5", "+z", 28, 9, 10)
    part.save_part(str(tmp_path / "wizard.sldprt"))
    drawing = part.make_drawing(str(tmp_path / "wizard.pdf"))
    assert drawing["dimensions"] == 3 + 2 + 1, "width height depth, the hole's x and y, one callout with its sizes"


@pytest.mark.parametrize("size,sheet", [((100, 80, 8), "A4"), ((100, 80, 45), "A3")])
def test_every_dimension_is_on_the_sheet(part, tmp_path, size, sheet):
    """Four corner holes on a 100 x 80 plate put callouts left of and above the paper."""
    part.add_box(*size)
    for x, y in ((12, 12), (88, 12), (88, 68), (12, 68)):
        part.add_hole_wizard("counterbore", "M5", "+z", x, y, size[2])
    part.save_part(str(tmp_path / "plate.sldprt"))
    path = str(tmp_path / "plate.slddrw")
    assert part.make_drawing(path)["sheet"] == sheet
    mod = part._mod
    drawing = binding.wrap(part._sw.OpenDoc6(path, 3, 1, "", 0, 0)[0], mod.IDrawingDoc)
    try:
        width, height = binding.wrap(drawing.GetCurrentSheet(), mod.ISheet).GetProperties2()[5:7]
        view, off, outlines = binding.wrap(drawing.GetFirstView(), mod.IView), [], []
        while (view := binding.wrap(view.GetNextView(), mod.IView)) is not None:
            outlines.append(view.GetOutline())
            for note in view.GetAnnotations() or ():
                note = binding.wrap(note, mod.IAnnotation)
                x, y = note.GetPosition()[:2]
                if not (0.005 < x < width - 0.005 and 0.005 < y < height - 0.005):
                    off.append((note.GetName(), round(x * 1000), round(y * 1000)))
    finally:
        part._sw.CloseDoc(binding.wrap(drawing, mod.IModelDoc2).GetTitle())
    assert off == [], "dimensions fall off the paper"
    front, top, right, iso = outlines
    assert top[3] < front[1] and front[2] < right[0] < right[2] < iso[0], "views overlap"


def test_a_drawing_can_be_kept_to_edit(part, tmp_path):
    holed_box(part, tmp_path)
    drawing = part.make_drawing(str(tmp_path / "holed_box.slddrw"))
    assert drawing["path"].lower().endswith(".slddrw") and drawing["bytes"] > 1000


@pytest.mark.parametrize("name", ["holed_box.pdf", "holed_box.slddrw"])
def test_a_drawing_closes_again(part, tmp_path, name):
    """The drawing is saved and closed: it would stay open in SolidWorks, and
    keep the part loaded after close_part."""
    holed_box(part, tmp_path)
    part.make_drawing(str(tmp_path / name))
    documents = part.list_documents()["documents"]
    assert [d["title"] for d in documents if d["type"] == "drawing"] == [], "the drawing stayed open"
    assert [d["title"] for d in documents if d["current"]] == ["holed_box.SLDPRT"], "the part should be current again"


def test_a_drawing_needs_the_part_saved(part, tmp_path):
    part.add_box(40, 20, 10)
    with pytest.raises(SolidWorksError, match="Save the part first"):
        part.make_drawing(str(tmp_path / "unsaved.pdf"))
