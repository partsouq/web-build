"""One bad object or one broken viewport must not fail a whole DWG (2026-11-11: 8 sheets of one
upload failed with "Drawing the DWG failed"). Run: pip install ezdxf==1.4.4 pymupdf==1.28.2 pytest;
python3 -m pytest tools/dwg/test_dwg2pdf.py"""
import json, math, os, subprocess, sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))


def line(a, b, c, d, owner="1F"):
    return {"type": "LINE", "layer": "0", "ownerBlockRecordSoftId": owner,
            "startPoint": {"x": a, "y": b}, "endPoint": {"x": c, "y": d}}


def drawing(ents, layouts=None):
    return {"header": {"MEASUREMENT": 1},
            "tables": {"LAYER": {"entries": [{"name": "0", "colorIndex": 7}]},
                       "BLOCK_RECORD": {"entries": [{"name": "*Model_Space", "handle": "1F"},
                                                    {"name": "*Paper_Space", "handle": "PS"}]}},
            "objects": {"LAYOUT": layouts or []}, "entities": ents}


def sheet(extra_viewport):
    paper = [line(0, 0, 30, 30, "PS"), line(1, 1, 2, 2, "PS"), line(3, 3, 4, 4, "PS"),
             {"type": "VIEWPORT", "ownerBlockRecordSoftId": "PS", "viewportId": 1, "width": 400, "height": 300,
              "viewportCenter": {"x": 200, "y": 150}},
             dict({"type": "VIEWPORT", "ownerBlockRecordSoftId": "PS", "viewportId": 3}, **extra_viewport),
             {"type": "VIEWPORT", "ownerBlockRecordSoftId": "PS", "viewportId": 2, "width": 200, "height": 100,
              "viewportCenter": {"x": 150, "y": 100}, "viewHeight": 60, "viewCenter": {"x": 50, "y": 25}}]
    return drawing([line(0, 0, 100, 50), line(10, 10, 20, 40)] + paper,
                   [{"layoutName": "Sheet 1", "paperSpaceTableId": "PS",
                     "minLimit": {"x": 0, "y": 0}, "maxLimit": {"x": 420, "y": 297}}])


def run(tmp_path, d):
    src, pdf, rep = tmp_path / "in.json", tmp_path / "out.pdf", tmp_path / "rep.json"
    src.write_text(json.dumps(d))
    r = subprocess.run([sys.executable, os.path.join(HERE, "dwg2pdf.py"), str(src), str(pdf), str(rep)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-400:]
    assert pdf.exists()
    return json.loads(rep.read_text())


def test_object_without_points_is_skipped(tmp_path):
    bad = {"type": "LINE", "layer": "0", "ownerBlockRecordSoftId": "1F", "endPoint": {"x": 1, "y": 1}}
    rep = run(tmp_path, drawing([line(0, 0, 100, 50), line(10, 10, 20, 40), bad]))
    assert len(rep["pages"]) == 1 and rep["drawn"] == 2


@pytest.mark.parametrize("vp", [
    {"width": 1e-9, "height": 0, "viewportCenter": {"x": 10, "y": 10}, "viewHeight": 0},  # zero-size frame
    {"width": 100, "height": 100},                                                          # no centre
    {"width": 100, "height": 100, "viewportCenter": {"x": 50, "y": 50}, "viewHeight": "x"}, # unreadable zoom
])
def test_broken_viewport_does_not_lose_the_sheet(tmp_path, vp):
    rep = run(tmp_path, sheet(vp))
    assert [p["name"] for p in rep["pages"]] == ["Sheet 1"]
    assert rep["drawn"] >= 3  # paper lines (and the good viewport) are still drawn


def test_good_sheet_unchanged(tmp_path):
    rep = run(tmp_path, sheet({"width": 100, "height": 80, "viewportCenter": {"x": 300, "y": 200}}))
    assert rep["pages"][0]["viewports"] == 2
    assert not any(k.startswith("error:VIEWPORT") for k in rep["skipped_types"])
    assert not rep.get("model_fallback")


def test_broken_viewport_records_only_the_error_type(tmp_path):
    rep = run(tmp_path, sheet({"width": 100, "height": 100}))  # no centre: filtered before drawing
    rep2 = run(tmp_path, sheet({"width": 100, "height": 100, "viewportCenter": {"x": 50, "y": 50}, "viewHeight": "x"}))
    keys = [k for k in rep2["skipped_types"] if k.startswith("error:VIEWPORT")]
    assert keys == ["error:VIEWPORT:ValueError"]


def test_plan_outside_every_viewport_gets_its_own_page_first(tmp_path):
    """2026-11-11: 8 sheets came out as a title-block strip; the plan was outside every viewport frame."""
    d = sheet({"width": 1, "height": 1})  # filtered out
    for e in d["entities"]:
        if e.get("viewportId") == 2:
            e["viewCenter"] = {"x": 90000, "y": 90000}  # looks at an empty part of model space
    rep = run(tmp_path, d)
    assert rep["model_fallback"] is True
    # 29 Dec 2026: the sheet that shows none of the plan (empty frame + title block) is dropped,
    # so the customer is not charged for an empty page
    assert [p["name"] for p in rep["pages"]] == ["Model"]
    assert rep["dropped_empty_pages"] == 1
    assert all(v["inside"] == 0 for v in rep["viewports"])


def _grid_plan(ox, oy, n=12, size=100, owner="1F"):
    """A plan-like block of lines: n x n small squares, size units across, at (ox, oy)."""
    out, step = [], size / n
    for i in range(n):
        for j in range(n):
            x, y = ox + i * step, oy + j * step
            out += [line(x, y, x + step * 0.6, y, owner), line(x, y, x, y + step * 0.6, owner)]
    return out


def test_several_drawings_in_model_space_get_a_page_each(tmp_path):
    """10 Dec 2026: three floor plans side by side in model space came out as one thin strip,
    each plan too small to read. Each drawing now gets its own page."""
    ents = _grid_plan(0, 0) + _grid_plan(1000, 0) + _grid_plan(2000, 0)
    rep = run(tmp_path, drawing(ents))
    assert len(rep["pages"]) == 3
    for p in rep["pages"]:
        assert p["width_mm"] == 841 and p["height_mm"] > 700   # each plan fills its own A1 page


def test_one_drawing_with_a_stray_object_stays_one_page(tmp_path):
    ents = _grid_plan(0, 0) + [line(90000, 90000, 90001, 90001)]
    rep = run(tmp_path, drawing(ents))
    assert len(rep["pages"]) == 1 and rep["pages"][0]["height_mm"] > 700


def test_drawings_held_in_one_big_block_are_split(tmp_path):
    """10 Dec 2026: 12 MB plans kept every drawing inside one block; it must still split, page by page."""
    inner = _grid_plan(0, 0, owner="BB") + _grid_plan(1000, 0, owner="BB") + _grid_plan(2000, 0, owner="BB")
    d = drawing(inner + [{"type": "INSERT", "layer": "0", "ownerBlockRecordSoftId": "1F", "name": "PLAN", "insertionPoint": {"x": 0, "y": 0}}])
    d["tables"]["BLOCK_RECORD"]["entries"].append({"name": "PLAN", "handle": "BB", "basePoint": {"x": 0, "y": 0}})
    rep = run(tmp_path, d)
    assert len(rep["pages"]) == 3


def test_view_centre_uses_target_point_far_from_origin():
    # 2026-12-23: a plan billions of mm from the origin keeps its view target there; the view centre
    # is measured from that target, so ignoring it left every sheet as an empty title block.
    import dwg2pdf as d
    v = {"targetPoint": {"x": -3.4e9, "y": 2.9e9, "z": 0}, "viewDirection": {"x": 0, "y": 0, "z": 1}}
    cx, cy = d._view_center(v, (-4.0e8, 1.8e8), 0.0)
    assert abs(cx - (-3.8e9)) < 1 and abs(cy - 3.08e9) < 1
    # a quarter-turned view: the centre is turned back into world axes
    cx, cy = d._view_center(v, (-1.8e8, -4.0e8), math.pi / 2)
    assert abs(cx - (-3.4e9 - 4.0e8)) < 1 and abs(cy - (2.9e9 + 1.8e8)) < 1
    # no target: unchanged
    assert d._view_center({}, (5.0, 6.0), 0.0) == (5.0, 6.0)
