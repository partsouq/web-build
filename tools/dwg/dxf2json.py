"""Second DWG reader (1 Jan 2027): a DXF written by LibreDWG's sibling reader libdxfrw (dwg2dxf) is turned into
the same JSON shape that libredwg-web gives, so dwg2pdf.py draws it unchanged.

Used only when both libredwg-web builds cannot read a DWG (for example AutoCAD 2007 / AC1021 files that
open with "no drawing content"). Model space and all block definitions are written; paper layouts are
left out, so dwg2pdf.py draws model space (one page per drawing group).

Usage: python3 dxf2json.py in.dxf out.json
"""
import json, math, sys, logging
logging.disable(logging.WARNING)
import ezdxf

RAD = math.pi / 180


def pt(v):
    try:
        return {"x": float(v[0]), "y": float(v[1]), "z": float(v[2]) if len(v) > 2 else 0.0}
    except Exception:
        return {"x": 0.0, "y": 0.0, "z": 0.0}


def base(e):
    d = e.dxf
    out = {"type": e.dxftype(), "handle": str(d.get("handle", "")), "layer": d.get("layer", "0"),
           "colorIndex": int(d.get("color", 256)), "isVisible": not bool(d.get("invisible", 0))}
    tc = d.get("true_color", None)
    if tc is not None: out["color"] = int(tc); out["colorIndex"] = 257
    ex = d.get("extrusion", None)
    if ex is not None: out["extrusionDirection"] = pt(ex)
    return out


def text_of(e):
    d = e.dxf
    return {"text": d.get("text", ""), "startPoint": pt(d.get("insert", (0, 0))), "endPoint": pt(d.get("align_point", (0, 0))),
            "textHeight": float(d.get("height", 2.5)), "rotation": float(d.get("rotation", 0)) * RAD,
            "halign": int(d.get("halign", 0)), "valign": int(d.get("valign", 0))}


def conv(e):
    t = e.dxftype(); d = e.dxf
    try:
        o = base(e)
        if t == "LINE":
            o.update(startPoint=pt(d.start), endPoint=pt(d.end))
        elif t == "LWPOLYLINE":
            o.update(flag=1 if e.closed else 0, constantWidth=float(d.get("const_width", 0)),
                     vertices=[{"x": x, "y": y, "bulge": b} for x, y, s, w, b in e.get_points("xyseb")])
        elif t == "POLYLINE":
            if e.is_poly_face_mesh or e.is_polygon_mesh: return None
            o.update(type="POLYLINE2D", flag=1 if e.is_closed else 0,
                     vertices=[{"x": v.dxf.location[0], "y": v.dxf.location[1], "bulge": float(v.dxf.get("bulge", 0)), "flag": int(v.dxf.get("flags", 0))} for v in e.vertices])
        elif t == "CIRCLE":
            o.update(center=pt(d.center), radius=float(d.radius))
        elif t == "ARC":
            o.update(center=pt(d.center), radius=float(d.radius), startAngle=float(d.start_angle) * RAD, endAngle=float(d.end_angle) * RAD)
        elif t == "ELLIPSE":
            o.update(center=pt(d.center), majorAxisEndPoint=pt(d.major_axis), axisRatio=float(d.ratio),
                     startAngle=float(d.start_param), endAngle=float(d.end_param))
        elif t == "SPLINE":
            o.update(degree=int(d.degree), controlPoints=[pt(p) for p in e.control_points], fitPoints=[pt(p) for p in e.fit_points],
                     knots=[float(k) for k in e.knots])
        elif t in ("SOLID", "TRACE", "3DFACE"):
            for i in range(4):
                v = d.get(f"vtx{i}", None)
                if v is not None: o[f"corner{i + 1}"] = pt(v)
        elif t == "HATCH":
            paths = []
            for p in e.paths:
                if p.type == 1 or hasattr(p, "vertices"):  # polyline path
                    paths.append({"vertices": [{"x": v[0], "y": v[1], "bulge": v[2] if len(v) > 2 else 0} for v in p.vertices]})
                else:
                    eds = []
                    for ed in p.edges:
                        k = ed.type.name if hasattr(ed.type, "name") else str(ed.type)
                        if k == "LINE": eds.append({"type": 1, "start": pt(ed.start), "end": pt(ed.end)})
                        elif k == "ARC": eds.append({"type": 2, "center": pt(ed.center), "radius": ed.radius, "startAngle": ed.start_angle * RAD, "endAngle": ed.end_angle * RAD, "isCCW": 1 if ed.ccw else 0})
                        elif k == "ELLIPSE": eds.append({"type": 3, "center": pt(ed.center), "end": pt(ed.major_axis), "lengthOfMinorAxis": ed.ratio, "startAngle": ed.start_param, "endAngle": ed.end_param})
                        elif k == "SPLINE": eds.append({"type": 4, "degree": ed.degree, "controlPoints": [pt(c) for c in ed.control_points]})
                    paths.append({"edges": eds})
            o.update(solidFill=1 if e.dxf.get("solid_fill", 0) else 0, boundaryPaths=paths)
        elif t == "TEXT":
            o.update(text_of(e))
        elif t == "MTEXT":
            o.update(text=e.text, insertionPoint=pt(d.insert), textHeight=float(d.get("char_height", 2.5)),
                     rotation=float(d.get("rotation", 0)) * RAD, attachmentPoint=int(d.get("attachment_point", 1)),
                     lineSpacing=float(d.get("line_spacing_factor", 1)), direction=pt(d.get("text_direction", (1, 0, 0))) if d.hasattr("text_direction") else {})
        elif t == "INSERT":
            o.update(name=d.name, insertionPoint=pt(d.insert), xScale=float(d.get("xscale", 1)), yScale=float(d.get("yscale", 1)),
                     rotation=float(d.get("rotation", 0)) * RAD, columnCount=int(d.get("column_count", 1)), rowCount=int(d.get("row_count", 1)),
                     columnSpacing=float(d.get("column_spacing", 0)), rowSpacing=float(d.get("row_spacing", 0)),
                     attribs=[dict(base(a), type="ATTRIB", flags=int(a.dxf.get("flags", 0)), text=text_of(a), alignmentPoint=pt(a.dxf.get("align_point", (0, 0)))) for a in e.attribs])
        elif t == "DIMENSION":
            o.update(name=d.get("geometry", ""))
        elif t == "LEADER":
            o.update(vertices=[pt(v) for v in e.vertices])
        else:
            return o  # other types are skipped by dwg2pdf.py and counted in its report
        return o
    except Exception:
        return None


def main():
    src, out = sys.argv[1], sys.argv[2]
    doc = ezdxf.readfile(src)
    layers = [{"name": l.dxf.name, "colorIndex": abs(int(l.dxf.get("color", 7))), "off": l.dxf.get("color", 7) < 0,
               "frozen": bool(int(l.dxf.get("flags", 0)) & 1), "plotFlag": int(l.dxf.get("plot", 1))} for l in doc.layers]
    blocks, ents = [], []
    ms_handle = "MS"
    for b in doc.blocks:
        name = b.name
        if name.lower().startswith("*paper_space"): continue
        if name.lower() == "*model_space":
            blocks.append({"name": "*Model_Space", "handle": ms_handle, "basePoint": pt((0, 0, 0)), "entities": []})
            continue
        kids = [k for k in (conv(e) for e in b) if k]
        blk = b.block
        blocks.append({"name": name, "handle": "B" + str(blk.dxf.handle), "basePoint": pt(blk.dxf.get("base_point", (0, 0, 0))),
                       "flags": int(blk.dxf.get("flags", 0)), "entities": kids})
    for e in doc.modelspace():
        k = conv(e)
        if k: k["ownerBlockRecordSoftId"] = ms_handle; ents.append(k)
    data = {"header": {}, "tables": {"LAYER": {"entries": layers}, "BLOCK_RECORD": {"entries": blocks}}, "objects": {"LAYOUT": []}, "entities": ents}
    json.dump(data, open(out, "w"))
    print(json.dumps({"entities": len(ents), "blocks": len(blocks)}))


if __name__ == "__main__":
    main()
