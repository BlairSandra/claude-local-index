# -*- coding: utf-8 -*-
"""Append-only region precision pass for ClaudeLocalIndex.

This module does not replace OCR/Qwen output. It adds separate model evidence
from auto-detected zoomed regions. Exact claims remain model-derived until
the original image is opened by Claude.
"""
from __future__ import annotations

import base64
import io
import json
import os
from pathlib import Path
import time
import urllib.request

from PIL import Image, ImageEnhance, ImageOps

OLLAMA = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
MODEL = os.environ.get("VISION_MODEL", "qwen3-vl:8b-instruct")
TIMEOUT = int(os.environ.get("CLIX_PRECISION_TIMEOUT", "240"))
MAX_REGIONS = int(os.environ.get("CLIX_PRECISION_MAX_REGIONS", "6"))
MAX_EDGE = int(os.environ.get("CLIX_PRECISION_MAX_EDGE", "1800"))
# V2: visually audit the far right for distinct partly cropped graphs.
EDGE_AUDIT_ENABLED = os.environ.get("CLIX_PRECISION_EDGE_AUDIT", "1") != "0"
# V3: OpenCV provides scale-normalized candidate geometry, never verified graph data.
GEOMETRY_AUDIT_ENABLED = os.environ.get("CLIX_PRECISION_GEOMETRY_AUDIT", "1") != "0"
TABLE_AUDIT_ENABLED = os.environ.get("CLIX_PRECISION_TABLE_AUDIT", "1") != "0"

EDGE_SCAN_PROMPT = r"""
Look ONLY at pixels in this RIGHT-HAND CROP of a whiteboard image.
Find any distinct SECOND plot/chart/graph that has its own baseline, axes, or bar group.
Do not count the rightmost bars of a preceding graph as a second graph.
Do not identify formulas, letters, or decorative lines as graphs.
Partly cut-off charts still count if their visible plotted marks are clear.
Use bounding boxes from 0 to 1000 relative to THIS CROP, not the whole photograph.
If no separate graph can be confirmed, return an empty regions list.
Return JSON ONLY: {"regions":[{"type":"graph","bbox":[x1,y1,x2,y2],"uncertain":true,"reason":"visible evidence"}],"global_unclear":[]}
"""


DETECT_PROMPT = r"""
Look ONLY at the attached image pixels.
Find visual regions that deserve a separate zoomed reread.

Return JSON only:
{
  "regions": [
    {
      "type": "table|formula|graph|diagram|text",
      "bbox": [x1,y1,x2,y2],
      "uncertain": true,
      "reason": "short factual reason"
    }
  ],
  "global_unclear": []
}

Rules:
- bbox coordinates are integers from 0 to 1000 relative to the whole image.
- Include distinct tables, formulas, graphs/charts and diagrams separately.
- If there are TWO separate graphs, return TWO graph regions (including a graph partly outside the photograph).
- Never merge a separate right-hand plot into a nearby formula region.
- For a table, include all visible data columns and frequency values, not just class intervals.
- Mark uncertain=true for handwriting, tiny text, cropped content, overlap,
  occlusion, weak contrast or ambiguous digits/symbols.
- Do not invent regions outside the visible image.
- Do not compute values.
- Prefer up to 6 meaningful regions, not dozens of tiny fragments.
"""

TYPE_PROMPTS = {
    "table": r"""
This is a zoomed TABLE region. Read ONLY visible pixels.
Return JSON only with:
{
 "region_type":"table",
 "directly_visible":[],
 "structured_rows":[],
 "computed_or_inferred":[],
 "unclear":[],
 "cropped_edges":[]
}
Rules:
- Preserve headers and rows exactly as visible, in left-to-right order.
- Each structured_rows entry MUST be one HORIZONTAL row, not a sequential
  list of numbers taken from different heights in the image.
- Look for all columns, including frequency/count columns on the RIGHT of class intervals.
- Align frequency values with the matching class interval by their VERTICAL position.
- Beware graph tick labels and overlaid chart numbers near the table: do not
  shift frequency counts up or down by one row.
- structured_rows MUST list all visibly complete rows as arrays of cells, when rows are visible.
- Do not leave structured_rows empty when multiple visible rows can be confidently paired.
- Report any ambiguous individual cell in unclear rather than filling it in.
- A value derived only from sums/arithmetic/context belongs in computed_or_inferred,
  NOT directly_visible.
- Never fill a missing cell from totals.
- Preserve visible colors by naming them in directly_visible when relevant.
- Use [UNCLEAR] instead of guessing a digit.
""",
    "formula": r"""
This is a zoomed FORMULA region. Read ONLY visible pixels.
Return JSON only with:
{
 "region_type":"formula",
 "directly_visible":[],
 "structured_rows":[],
 "computed_or_inferred":[],
 "unclear":[],
 "cropped_edges":[]
}
Rules:
- Copy mathematical symbols and visible expressions as literally as possible.
- Do not solve or simplify.
- Do not replace an unreadable numeral using arithmetic.
- If only the left side of a formula is visible, record only that.
- Use [UNCLEAR] for uncertain characters.
""",
    "graph": r"""
This is a zoomed GRAPH/CHART region. Read ONLY visible pixels.
Return JSON only with:
{
 "region_type":"graph",
 "directly_visible":[],
 "structured_rows":[],
 "computed_or_inferred":[],
 "unclear":[],
 "cropped_edges":[]
}
Rules:
- Record graph type if visible, axes, tick labels, scales, bar/point/line geometry,
  visible numerical labels and whether the graph is cropped.
- Read heights of bars FROM LEFT TO RIGHT, aligning each bar with its x position.
- Distinguish bar values from y-axis tick labels and unrelated handwriting.
- Put unreadable tick labels, value labels, or clipped graph lines into unclear.
- Do not extend lines, bars or axes beyond what is visible.
- Do not infer missing bars or values.
- If a bar has no readable value, say so in unclear.
""",
    "diagram": r"""
This is a zoomed DIAGRAM/SCHEME region. Read ONLY visible pixels.
Return JSON only with:
{
 "region_type":"diagram",
 "directly_visible":[],
 "structured_rows":[],
 "computed_or_inferred":[],
 "unclear":[],
 "cropped_edges":[]
}
Rules:
- Record visible blocks/nodes, arrows, directions, connections, labels and order.
- Do not create missing arrows or relationships.
- Use [UNCLEAR] when a label or connection cannot be read.
""",
    "text": r"""
This is a zoomed TEXT region. Read ONLY visible pixels.
Return JSON only with:
{
 "region_type":"text",
 "directly_visible":[],
 "structured_rows":[],
 "computed_or_inferred":[],
 "unclear":[],
 "cropped_edges":[]
}
Rules:
- Transcribe only visible text.
- Do not correct from context.
- Use [UNCLEAR] instead of guessing.
""",
}


def _request(payload, timeout=TIMEOUT):
    req = urllib.request.Request(
        OLLAMA + "/api/chat",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def _encode(image: Image.Image, max_edge=MAX_EDGE):
    im = ImageOps.exif_transpose(image).convert("RGB")
    if max(im.size) > max_edge:
        im.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=91, optimize=True)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _ask(image: Image.Image, prompt: str, num_predict=900):
    payload = {
        "model": MODEL,
        "stream": False,
        "think": False,
        "format": "json",
        "messages": [{
            "role": "user",
            "content": prompt,
            "images": [_encode(image)],
        }],
        "options": {
            "temperature": 0,
            "num_ctx": 8192,
            "num_predict": num_predict,
        },
    }
    started = time.monotonic()
    result = _request(payload)
    raw = str(result.get("message", {}).get("content", "")).strip()
    try:
        parsed = json.loads(raw)
    except Exception:
        parsed = None
    return {
        "raw": raw,
        "parsed": parsed,
        "done_reason": result.get("done_reason"),
        "seconds": round(time.monotonic() - started, 1),
    }


def should_run(base_description: str) -> bool:
    text = str(base_description or "").lower()
    triggers = (
        "table", "formula", "equation", "graph", "chart", "diagram",
        "whiteboard", "handwritten", "unclear", "cropped",
        "таблиц", "формул", "граф", "диаграм", "рукопис",
    )
    return any(x in text for x in triggers)


def _bbox(value):
    if not isinstance(value, list) or len(value) != 4:
        return None
    if not all(type(x) in (int, float) for x in value):
        return None
    x1, y1, x2, y2 = [max(0.0, min(1000.0, float(x))) for x in value]
    if x2 <= x1 or y2 <= y1:
        return None
    if (x2 - x1) * (y2 - y1) < 2500:
        return None
    return [x1, y1, x2, y2]


def _iou(a, b):
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    ix1, iy1, ix2, iy2 = max(ax1,bx1), max(ay1,by1), min(ax2,bx2), min(ay2,by2)
    iw, ih = max(0, ix2-ix1), max(0, iy2-iy1)
    inter = iw * ih
    aa = (ax2-ax1)*(ay2-ay1)
    bb = (bx2-bx1)*(by2-by1)
    return inter / max(aa + bb - inter, 1)


def normalize_regions(detector):
    if not isinstance(detector, dict):
        return []
    raw = detector.get("regions")
    if not isinstance(raw, list):
        return []
    prepared = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        typ = str(item.get("type", "")).strip().lower()
        if typ not in TYPE_PROMPTS:
            continue
        box = _bbox(item.get("bbox"))
        if box is None:
            continue
        prepared.append({
            "type": typ,
            "bbox": box,
            "uncertain": bool(item.get("uncertain", False)),
            "reason": str(item.get("reason", ""))[:240],
        })

    priority = {"table": 0, "formula": 1, "graph": 2, "diagram": 3, "text": 4}
    prepared.sort(key=lambda r: (
        0 if r["uncertain"] else 1,
        priority.get(r["type"], 9),
        -((r["bbox"][2]-r["bbox"][0])*(r["bbox"][3]-r["bbox"][1])),
    ))

    chosen = []
    for item in prepared:
        if any(item["type"] == old["type"] and _iou(item["bbox"], old["bbox"]) > 0.72 for old in chosen):
            continue
        chosen.append(item)
        if len(chosen) >= MAX_REGIONS:
            break
    return chosen


def _crop(image: Image.Image, box):
    w, h = image.size
    x1, y1, x2, y2 = box
    px1, py1 = int(w*x1/1000), int(h*y1/1000)
    px2, py2 = int(w*x2/1000), int(h*y2/1000)
    pad_x = max(12, int((px2-px1) * 0.07))
    pad_y = max(12, int((py2-py1) * 0.07))
    px1, py1 = max(0, px1-pad_x), max(0, py1-pad_y)
    px2, py2 = min(w, px2+pad_x), min(h, py2+pad_y)
    crop = image.crop((px1, py1, px2, py2)).convert("RGB")
    if max(crop.size) < 1500:
        scale = min(3.0, 1500 / max(max(crop.size), 1))
        crop = crop.resize(
            (max(1, int(crop.width*scale)), max(1, int(crop.height*scale))),
            Image.Resampling.LANCZOS,
        )
    crop = ImageEnhance.Contrast(crop).enhance(1.08)
    crop = ImageEnhance.Sharpness(crop).enhance(1.12)
    return crop


def _expanded_crop_bbox(region):
    """V2 crop padding that does NOT change original detector evidence."""
    x1, y1, x2, y2 = region["bbox"]
    typ = region["type"]
    if typ == "table":
        # Detectors sometimes draw a bbox around first column only.
        width = x2 - x1
        x1 = max(0.0, x1 - 20)
        # Include frequency values on the far side of the divider, without
        # treating nearby chart annotations as extra table rows.
        x2 = min(1000.0, x2 + max(195.0, width * 0.55))
        y1 = max(0.0, y1 - 18)
        y2 = min(1000.0, y2 + 18)
    elif typ == "graph":
        x1 = max(0.0, x1 - 25)
        x2 = min(1000.0, x2 + 65)
        y1 = max(0.0, y1 - 15)
        y2 = min(1000.0, y2 + 45)
    elif typ == "formula":
        # STAGE5_FORMULA_CONTEXT_V1: a model box often clips the beginning
        # of a handwritten expression (e.g. its operator or descriptor).
        # Keep a *larger image crop*, not a guessed textual completion.
        # Only expand strongly for narrow formulas toward the photo edge;
        # elsewhere use a small proportional context band.
        span = x2 - x1
        left_context = max(24.0, min(115.0, span * 0.50))
        x1 = max(0.0, x1 - left_context)
        x2 = min(1000.0, x2 + 15)
        y1 = max(0.0, y1 - 25)
        y2 = min(1000.0, y2 + 25)
    else:
        x1 = max(0.0, x1 - 10)
        x2 = min(1000.0, x2 + 10)
    return [x1, y1, x2, y2]


def _edge_graph_audit(image, regions):
    """Independent, non-authoritative visual scan for a missing right-side graph."""
    if not EDGE_AUDIT_ENABLED:
        return regions, "disabled"
    if not any(r["type"] == "graph" for r in regions):
        return regions, "skipped_no_graph"
    if len([r for r in regions if r["type"] == "graph"]) >= 2:
        return regions, "skipped_two_graphs_already_found"
    if len(regions) >= MAX_REGIONS:
        return regions, "skipped_region_limit"

    # Scan a potentially missed right-edge graph independent of formula OCR.
    # An empty response is valid; this cannot guarantee full recall.
    x0, y0, x3, y3 = 700.0, 320.0, 1000.0, 820.0
    w, h = image.size
    right = image.crop((int(w*x0/1000), int(h*y0/1000), w, int(h*y3/1000)))
    result = _ask(right, EDGE_SCAN_PROMPT, num_predict=650)
    found = normalize_regions(result.get("parsed"))
    added = 0
    for r in found:
        if r["type"] != "graph":
            continue
        b = r["bbox"]
        global_box = [
            x0 + b[0]*(x3-x0)/1000,
            y0 + b[1]*(y3-y0)/1000,
            x0 + b[2]*(x3-x0)/1000,
            y0 + b[3]*(y3-y0)/1000,
        ]
        # Must be in far right. A trailing part of the main plot is not new.
        if global_box[0] < 790.0:
            continue
        if any(_iou(global_box, old["bbox"]) > 0.18 for old in regions if old["type"] == "graph"):
            continue
        regions.append({
            "type": "graph", "bbox": global_box,
            "uncertain": True,
            "reason": "Additional distinct right-side graph from independent crop audit; " + r.get("reason", ""),
        })
        added += 1
        if len(regions) >= MAX_REGIONS:
            break
    return regions, "extra_graphs_%d" % added




TABLE_AUDIT_PROMPT = r"""
This is a CROP containing a HANDWRITTEN TABLE, possibly with a graph to its right.
Read each table row separately in the same horizontal band as its class label.
Never include graph-axis tick numbers or bar labels as table frequency values.
A handwritten count between adjacent rows is NOT automatically the count of the nearest row.
If count-to-row alignment is uncertain, put "[UNCLEAR]" as that cell.
Return JSON ONLY:
{"region_type":"table","directly_visible":[],"structured_rows":[],
 "computed_or_inferred":[],"unclear":[],"cropped_edges":[]}
- Return one array per visibly supported table row, in top-to-bottom order.
- Do not add, drop, shift, guess, infer, or complete table rows.
- Put a specific uncertain row/cell in unclear.
- Output every visible entry verbatim; do not use sums or context.
"""


def _norm_table_label(value):
    """Use labels only as matching keys; do not assert their correctness."""
    import re
    return re.sub(r"[^0-9a-z]+", "", str(value).lower())


# CLIX_TABLE_CELL_AUDIT_V334

def _v334_match_cell_text(left, right):
    """Compare exact visible symbols allowing ONLY whitespace/Unicode normalization.

    No arithmetic evaluation, numeric similarity, fuzzy matching, or global
    substitutions (notably never converts handwritten b to digit 6).
    """
    import re
    import unicodedata
    def norm(value):
        return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(value))).casefold()
    return bool(norm(left)) and norm(left) == norm(right)


def _v334_safe_merge_index(first, second):
    """Find one consistent split position for a list-vs-dict table mismatch.

    Needs a separately reported visible first-pass schema matching object keys,
    at least two agreeing data rows and a non-numeric merged expression.
    Returns None for unsafe schemas, missing/duplicate labels, or ambiguity.
    """
    import re
    rows1, rows2 = first.get("structured_rows"), second.get("structured_rows")
    fields = second.get("_structured_fields", [])
    visible = first.get("directly_visible", [])
    if not (isinstance(rows1, list) and isinstance(rows2, list)
            and isinstance(fields, list) and isinstance(visible, list)
            and len(rows1) == len(rows2) >= 2 and len(fields) >= 3
            and len(visible) == len(fields)):
        return None
    if any(_norm_table_label(a) != _norm_table_label(b)
           for a, b in zip(visible, fields)):
        return None
    if (any(not isinstance(row, list) for row in rows1 + rows2)
            or any(len(r1) != len(fields) + 1 or len(r2) != len(fields)
                   for r1, r2 in zip(rows1, rows2))):
        return None
    labels1 = [_norm_table_label(row[0]) for row in rows1]
    labels2 = [_norm_table_label(row[0]) for row in rows2]
    if (not all(labels1) or labels1 != labels2
            or len(labels1) != len(set(labels1))):
        return None
    def join_matches(row1, row2, at):
        if (_v334_match_cell_text(row1[at], "[UNCLEAR]")
                or _v334_match_cell_text(row1[at + 1], "[UNCLEAR]")):
            return False
        # Prevent combinatorial ambiguity, e.g. separate 1 and 2 vs 12.
        if (re.fullmatch(r"\d+", str(row1[at]).strip())
                and re.fullmatch(r"\d+", str(row1[at + 1]).strip())):
            return False
        return _v334_match_cell_text(
            str(row1[at]) + str(row1[at + 1]), row2[at]
        )
    candidates = []
    # First two fields and final field must remain independently auditable.
    for at in range(2, len(fields) - 1):
        agreeing = 0
        for row1, row2 in zip(rows1, rows2):
            if not join_matches(row1, row2, at):
                continue
            # Require agreement in at least the class, frequency and last cell.
            if (not _v334_match_cell_text(row1[0], row2[0])
                    or not _v334_match_cell_text(row1[1], row2[1])
                    or not _v334_match_cell_text(row1[-1], row2[-1])):
                continue
            agreeing += 1
        if agreeing >= 2:
            candidates.append(at)
    return candidates[0] if len(candidates) == 1 else None


def _v334_expand_audited_row(first_row, second_row, split_at):
    """Align merged second-pass cell without fabricating its split content.

    If merged text disagrees, BOTH corresponding first-pass cells are marked
    contested; all other independently matched cells remain available.
    """
    if (not isinstance(first_row, list) or not isinstance(second_row, list)
            or len(first_row) != len(second_row) + 1
            or not 2 <= split_at < len(second_row) - 1
            or not _v334_match_cell_text(first_row[0], second_row[0])):
        return None
    left = second_row[:split_at]
    right = second_row[split_at + 1:]
    if _v334_match_cell_text(
        str(first_row[split_at]) + str(first_row[split_at + 1]),
        second_row[split_at],
    ):
        middle = [first_row[split_at], first_row[split_at + 1]]
    else:
        # Mismatch placeholders are consumed by the original strict cell-by-cell
        # crosschecker; its output is [UNCLEAR] for disputed cells only.
        middle = ["[AUDIT_MERGED_CELL_CONFLICT]", "[AUDIT_MERGED_CELL_CONFLICT]"]
    return left + middle + right

def _crosscheck_table(first, second):
    """Two model passes can disagree; never declare agreement pixel verification.

    If data alignment differs or is unverified, suppress disputed cell values
    instead of silently storing a contradictory frequency as directly visible.
    """
    r1 = first.get("structured_rows", [])
    r2 = second.get("structured_rows", [])
    warn = []
    if not r1 or not r2:
        first["unclear"].append(
            "[UNCLEAR: table audit lacked complete structured rows; consult original image.]"
        )
        return first, "incomplete"

    # Duplicate labels cannot be safely aligned. Never infer row order from counts.
    second_map = {}
    for row in r2:
        if not row or not _norm_table_label(row[0]):
            continue
        key = _norm_table_label(row[0])
        if key in second_map:
            second_map[key] = None
        else:
            second_map[key] = row

    # V3.3.4: only a structurally supported list/dict split can be reconciled.
    v334_merge_index = _v334_safe_merge_index(first, second)
    v334_merged_any = False
    matched = set()
    result = []
    skipped_unverified_header = False
    field_names = second.get("_structured_fields", [])
    for idx, row in enumerate(r1):
        if not row: continue
        new_row = list(row)
        key = _norm_table_label(row[0])
        other = second_map.get(key)
        if not key or other is None:
            # A dict-shaped second reading supplies schema keys, not a visual header.
            # Preserve the first-pass header but explicitly mark it unverified.
            is_field_header = (
                idx == 0
                and isinstance(field_names, list)
                and len(field_names) == len(row) >= 2
                and all(_norm_table_label(cell) == _norm_table_label(field)
                        for cell, field in zip(row, field_names))
            )
            if is_field_header:
                skipped_unverified_header = True
                warn.append("[UNCLEAR: table header is visible only in the first model reading; "
                            "second-pass dictionary keys are not independent pixel verification.]")
            else:
                for col in range(1, len(new_row)):
                    new_row[col] = "[UNCLEAR]"
                warn.append("[UNCLEAR: row %s not independently aligned in second reading.]" % str(row[0])[:100])
        else:
            matched.add(key)
            # V3.3.4: normalize only verified adjacent-cell grouping, then
            # reuse original strict per-cell comparison for every other field.
            if v334_merge_index is not None and len(new_row) == len(other) + 1:
                v334_aligned = _v334_expand_audited_row(new_row, other, v334_merge_index)
                if v334_aligned is not None:
                    other = v334_aligned
                    v334_merged_any = True
            if len(new_row) != len(other):
                for col in range(1, len(new_row)):
                    new_row[col] = "[UNCLEAR]"
                warn.append("[UNCLEAR: row %s differs in column count across readings.]" % str(row[0])[:100])
            else:
                for col in range(1, len(new_row)):
                    if str(new_row[col]).strip() != str(other[col]).strip():
                        new_row[col] = "[UNCLEAR]"
                        warn.append("[UNCLEAR: row %s, column %d conflicting readings; original image required.]" % (str(row[0])[:100], col+1))
        result.append(new_row)
    compared_length = len(r1) - int(skipped_unverified_header)
    if len(matched) != len(second_map) or compared_length != len(r2):
        warn.append("[UNCLEAR: different table row counts/order between two model passes; review original image.]")
    first["structured_rows"] = result
    first["unclear"].extend(warn)
    if not warn:
        status = "two_model_passes_agree_not_pixel_verified"
    elif skipped_unverified_header and len(warn) == 1 and len(matched) == len(second_map):
        status = "data_rows_agree_header_unverified"
    else:
        status = "conflict"
    if v334_merged_any and status == "two_model_passes_agree_not_pixel_verified":
        status = "data_cells_agree_after_safe_join_not_pixel_verified"
    return first, status


def _geometry_right_candidate(image, regions):
    """Scale-normalized OpenCV *candidate*, not proof of a second chart.

    Works for bar/axis-like right-edge geometry; other graphs can be missed.
    Image pixels are never changed, only an in-memory resize is inspected.
    """
    if not GEOMETRY_AUDIT_ENABLED:
        return None, "disabled"
    charts = [r for r in regions if r["type"] == "graph"]
    if not charts:
        return None, "skipped_no_primary_graph"
    if len(charts) >= 2:
        return None, "skipped_two_graphs_already_found"
    try:
        import cv2
        import numpy as np
    except ImportError:
        return None, "dependencies_missing_opencv_numpy"
    src = ImageOps.exif_transpose(image).convert("RGB")
    if max(src.size) > 2048:
        scale = 2048.0 / max(src.size)
        src = src.resize((max(1,int(round(src.width*scale))),
                          max(1,int(round(src.height*scale)))), Image.Resampling.LANCZOS)
    pixels = np.asarray(src)
    height, width = pixels.shape[:2]
    # Anchor search to detected main graph, not a hardcoded source filename.
    # This intentionally targets separate graphs partly cropped at the right.
    primary = max(charts, key=lambda r: r["bbox"][2])
    pb = primary["bbox"]
    left = max(.70, pb[2] / 1000.0 + .02)
    top = max(0.0, pb[1] / 1000.0 + .165)
    bottom = min(1.0, pb[3] / 1000.0 + .18)
    x0, y0 = int(width*left), int(height*top)
    x1, y1 = width, int(height*bottom)
    if x1-x0 < 80 or y1-y0 < 100:
        return None, "insufficient_scan_area"
    roi = pixels[y0:y1, x0:x1]
    rh, rw = roi.shape[:2]
    gray = cv2.cvtColor(roi, cv2.COLOR_RGB2GRAY)
    edges = cv2.Canny(gray,50,140)
    segments = cv2.HoughLinesP(edges,1,np.pi/180,threshold=25,
                              minLineLength=max(30,int(rw*.10)),maxLineGap=15)
    horizontal, vertical = [], []
    if segments is not None:
        for coords in segments[:,0]:
            ax,ay,bx,by=map(int,coords)
            dx,dy=abs(bx-ax),abs(by-ay)
            if dx >= rw*.18 and dy <= max(5,dx*.12):
                horizontal.append((ax,ay,bx,by))
            if dy >= rh*.08 and dx <= max(8,dy*.14):
                vertical.append((ax,ay,bx,by))
    groups=[]
    for line in sorted(horizontal,key=lambda p:(p[1]+p[3])/2):
        mid=(line[1]+line[3])/2
        lo,hi=min(line[0],line[2]),max(line[0],line[2])
        candidates=[g for g in groups if abs(g["y"]-mid)<=11
                    and hi>=g["xmin"]-26 and lo<=g["xmax"]+26]
        if candidates:
            g=candidates[0]
            g["xmin"]=min(lo,g["xmin"])
            g["xmax"]=max(hi,g["xmax"])
            g["y"]=(g["y"]*g["n"]+mid)/(g["n"]+1)
            g["n"]+=1
        else:
            groups.append({"xmin":lo,"xmax":hi,"y":mid,"n":1})
    baselines=[g for g in groups if (g["xmax"]-g["xmin"]>=rw*.4 and
              rh*.36<=g["y"]<=rh*.83)]
    best=None
    for g in baselines:
        by=g["y"]
        near=[ln for ln in vertical if abs(max(ln[1],ln[3])-by)<=max(24,rh*.04)]
        xs=[]
        for ln in sorted(near,key=lambda v:(v[0]+v[2])/2):
            mx=(ln[0]+ln[2])/2
            if not xs or mx-xs[-1]>=max(11,rw*.035):
                xs.append(mx)
        if best is None or len(xs)>len(best[1]):
            best=(g,xs)
    if not best or len(best[1])<3:
        return None,"geometry_not_confirmed"
    baseline, xs=best
    baseline_y=y0+baseline["y"]
    # Just the candidate portion: do not interpret chart data or invent labels.
    bx0=max(0, (x0+min(xs)-rw*.09)/width*1000)
    bx1=1000.0  # right edge is cropped in the camera frame
    by0=max(0,(baseline_y-height*.19)/height*1000)
    by1=min(1000,(baseline_y+height*.055)/height*1000)
    box=_bbox([bx0,by0,bx1,by1])
    if box is None:
        return None,"invalid_geometry_bbox"
    if any(_iou(box,p["bbox"])>.18 for p in charts):
        return None,"geometry_overlaps_existing_graph"
    return {"type":"graph","bbox":box,"uncertain":True,
            "reason":"GEOMETRY_CANDIDATE_ONLY: scale-normalized axis/bar-like line pattern; Qwen must reread; not verified as graph."}, "geometry_candidate_unverified"


def _add_geometry_candidate(image, regions):
    found, status=_geometry_right_candidate(image,regions)
    if found:
        if len(regions)>=MAX_REGIONS:
            return regions,"skipped_region_limit"
        regions.append(found)
        return regions,status
    return regions,status

def _clean_region_result(obj, expected_type):
    if not isinstance(obj, dict):
        return {
            "region_type": expected_type,
            "directly_visible": [],
            "structured_rows": [],
            "computed_or_inferred": [],
            "unclear": ["[UNCLEAR: invalid JSON from model]"],
            "cropped_edges": [],
        }

    def strings(key):
        value = obj.get(key, [])
        if not isinstance(value, list):
            return []
        return [str(x)[:500] for x in value[:80]]

    rows = obj.get("structured_rows", [])
    clean_rows = []
    structured_fields = []
    row_warnings = []
    if isinstance(rows, list):
        for row_number, row in enumerate(rows[:80], 1):
            if isinstance(row, list):
                clean_rows.append([str(x)[:250] for x in row[:30]])
            elif isinstance(row, dict) and expected_type == "table":
                # A model may ignore the array-of-arrays instruction and return
                # objects, e.g. {"class":"800 - 999", "fa":"1"}.
                # Preserve the first object's field order as schema, never sort
                # by cell value or try to infer alignment from graph labels.
                if not structured_fields:
                    structured_fields = list(row.keys())[:30]
                if len(structured_fields) < 2:
                    row_warnings.append("[UNCLEAR: table object row has fewer than two fields.]")
                    continue
                if set(row.keys()) != set(structured_fields):
                    row_warnings.append(
                        "[UNCLEAR: table object row %d has different keys than the first row.]" % row_number
                    )
                cells = []
                for name in structured_fields:
                    value = row.get(name)
                    if value is None or isinstance(value, (dict, list)):
                        cells.append("[UNCLEAR]")
                        row_warnings.append(
                            "[UNCLEAR: table object row %d, field %s missing or non-scalar.]"
                            % (row_number, str(name)[:60])
                        )
                    else:
                        cells.append(str(value)[:250])
                clean_rows.append(cells)
            else:
                if expected_type == "table":
                    row_warnings.append("[UNCLEAR: unsupported table row type at row %d.]" % row_number)
    return {
        "region_type": expected_type,
        "directly_visible": strings("directly_visible"),
        "structured_rows": clean_rows,
        "_structured_fields": structured_fields,
        "computed_or_inferred": strings("computed_or_inferred"),
        "unclear": strings("unclear") + row_warnings,
        "cropped_edges": strings("cropped_edges"),
    }



def _guard_graph_bar_claims(cleaned):
    """Withhold self-contradictory *model claims*, never infer real bar heights.

    This cannot establish the actual number of bars from pixels. It only
    detects when model text says 'N bars' yet enumerates a Bar K where K>N.
    Explicitly contradicted numbers must not remain in directly_visible.
    """
    import re
    claims = cleaned.get("directly_visible", [])
    if not isinstance(claims, list):
        return "not_assessable"
    declared = []
    enumerated = []
    for item in claims:
        text = str(item).strip()
        m = re.search(r"\b(?:with|has|contains|showing)\s+(\d{1,3})\s+bars?\b", text, re.I)
        if m:
            declared.append(int(m.group(1)))
        m = re.match(r"^bar\s+(\d{1,3})\s*(?:\b|[:(])", text, re.I)
        if m:
            enumerated.append(int(m.group(1)))
    if not declared or not enumerated:
        return "not_assessable"
    if max(enumerated) <= min(declared) and len(set(declared)) == 1:
        return "no_explicit_count_conflict_detected_NOT_VERIFIED"
    kept, withheld = [], []
    for item in claims:
        text = str(item).strip()
        if re.search(r"\b(?:with|has|contains|showing)\s+\d{1,3}\s+bars?\b", text, re.I) or re.match(r"^bar\s+\d{1,3}\s*(?:\b|[:(])", text, re.I):
            withheld.append(text)
        else:
            kept.append(text)
    cleaned["directly_visible"] = kept
    warns = cleaned.setdefault("unclear", [])
    warns.append("[UNCLEAR: contradictory model bar counts: declared %s, numbered entries %s. All bar counts/heights below are unverified and withheld from directly_visible.]" % (declared, sorted(set(enumerated))))
    for item in withheld[:30]:
        warns.append("[UNCLEAR: unverified conflicting model graph claim: " + item[:300] + "]")
    return "contradictory_bar_claims_withheld"

# STAGE5_PRECISION_GUARDS_V1: conservative image-driven second opinions.
# These checks do not establish pixel truth or fabricate values.
# Keep all model disagreements explicitly visible as uncertainty.
_GRAPH_COUNT_AUDIT_PROMPT = r"""
Look ONLY at this zoomed, possibly cropped chart image.
Count only distinct drawn rectangular plotted bars whose visible edges and
baseline support their being bars. Ignore axis marks, letters, arrows, text,
and partial vertical strokes that might not be bars.
Do NOT use any values or numbers from a nearby table.
Return JSON only:
{"visible_bars": null, "chart_fully_in_frame": false, "reason": "brief visual evidence"}
Use null instead of a count if uncertain. A count of currently visible bars
must NEVER be called the total chart bar count when the plot is cropped.
"""

_FORMULA_PREFIX_AUDIT_PROMPT = r"""
Look ONLY at this enlarged photo crop of handwritten math.
Find the entire visible expression that ends near the RIGHT edge, including
letters or words to the LEFT of any equals sign. Some leading words may lie
left of the initially detected region. Do not invent missing symbols.
A short horizontal stroke after '=' can be a fraction bar, a minus sign,
or an unfinished symbol; mark it uncertain unless its meaning is visible.
Return JSON only:
{"visible_expression": "literal text or empty if unclear", "unclear": []}
Do not calculate, complete, correct, or use nearby frequency values.
"""


def _stage5_clip_graph_count(cleaned, region):
    """Withhold categorical counts for charts intersecting the photo frame.

    A crop may show N bars without showing the *complete* chart. The primary
    model has no verified ability to separate plotted columns from axes.
    Preserve raw claims inside unclear, not as established directly_visible.
    """
    import re
    bbox = region.get("bbox", []) if isinstance(region, dict) else []
    if len(bbox) != 4 or bbox[2] < 980.0:
        return [], "not_edge_cropped"
    claims = cleaned.get("directly_visible", [])
    if not isinstance(claims, list):
        return [], "no_claims"
    numeral = r"(?:\d{1,3}|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)"
    count_pattern = re.compile(r"\b" + numeral + r"\s+(?:visible\s+)?(?:bars?|columns?)\b", re.I)
    kept, withheld = [], []
    for entry in claims:
        text = str(entry)
        if count_pattern.search(text) and not re.search(r"\b(?:x[ -]?axis|y[ -]?axis|tick)\b", text, re.I):
            withheld.append(text)
        else:
            kept.append(text)
    if not withheld:
        return [], "no_count_claim"
    cleaned["directly_visible"] = kept
    cleaned.setdefault("unclear", []).append(
        "[UNCLEAR: chart touches photo edge: total bar/column count is not "
        "verifiable from this crop. Prior count claims withheld.]"
    )
    for text in withheld[:12]:
        cleaned["unclear"].append(
            "[UNCLEAR: cropped-chart count claim NOT VERIFIED: " + text[:260] + "]"
        )
    return withheld, "cropped_count_claims_withheld"


def _stage5_graph_count_second_opinion(crop, cleaned, withheld, ask):
    """Record a separate count hypothesis; never promote it into visible data."""
    if not withheld:
        return "not_needed"
    try:
        reread = ask(crop, _GRAPH_COUNT_AUDIT_PROMPT, num_predict=240)
    except Exception as exc:
        cleaned.setdefault("unclear", []).append(
            "[UNCLEAR: independent graph count audit unavailable: " + str(exc)[:150] + "]"
        )
        return "audit_failed"
    obj = reread.get("parsed") if isinstance(reread, dict) else None
    if not isinstance(obj, dict) or reread.get("done_reason") != "stop":
        cleaned.setdefault("unclear", []).append(
            "[UNCLEAR: independent graph count audit incomplete or malformed.]"
        )
        return "audit_unusable"
    count = obj.get("visible_bars")
    if isinstance(count, bool) or not isinstance(count, int) or not 0 <= count <= 60:
        cleaned.setdefault("unclear", []).append(
            "[UNCLEAR: independent crop could not safely count visible bars.]"
        )
        return "visible_count_unknown"
    reason = str(obj.get("reason", ""))[:170]
    cleaned.setdefault("unclear", []).append(
        "[UNCLEAR: second model pass suggests %d VISIBLE bars (not confirmed "
        "total and NOT pixel-verified); evidence: %s]" % (count, reason)
    )
    return "second_model_visible_count_hypothesis"


def _stage5_formula_terminal_guard(cleaned):
    """A bare horizontal mark after '=' is not a verified negative numeral."""
    import re
    raw_claims = cleaned.get("directly_visible", [])
    if not isinstance(raw_claims, list):
        return [], "no_claims"
    new_claims, suspicious = [], []
    for item in raw_claims:
        claim = str(item)
        if re.search(r"(?:=|≈)\s*[-−–—]\s*$", claim):
            suspicious.append(claim)
            new_claims.append(re.sub(r"[-−–—]\s*$", "[UNCLEAR]", claim))
        else:
            new_claims.append(claim)
    if suspicious:
        cleaned["directly_visible"] = new_claims
        for original in suspicious[:12]:
            cleaned.setdefault("unclear", []).append(
                "[UNCLEAR: bare terminal stroke after '=' may be a fraction bar, "
                "minus sign, or clipped expression; original model reading: "
                + original[:260] + "]"
            )
        return suspicious, "terminal_stroke_withheld"
    return [], "no_ambiguous_terminal_stroke"


def _stage5_formula_prefix_second_opinion(crop, cleaned, suspicious, ask):
    """Surface a wider-context model candidate only as uncertain evidence."""
    if not suspicious:
        return "not_needed"
    try:
        result = ask(crop, _FORMULA_PREFIX_AUDIT_PROMPT, num_predict=280)
    except Exception as exc:
        cleaned.setdefault("unclear", []).append(
            "[UNCLEAR: wider-context formula audit unavailable: " + str(exc)[:150] + "]"
        )
        return "audit_failed"
    obj = result.get("parsed") if isinstance(result, dict) else None
    if not isinstance(obj, dict) or result.get("done_reason") != "stop":
        cleaned.setdefault("unclear", []).append(
            "[UNCLEAR: wider-context formula audit incomplete or malformed.]"
        )
        return "audit_unusable"
    candidate = obj.get("visible_expression")
    if isinstance(candidate, str) and candidate.strip():
        cleaned.setdefault("unclear", []).append(
            "[UNCLEAR: enlarged-crop FORMULA CANDIDATE ONLY (not verified "
            "or promoted to direct transcription): " + candidate.strip()[:260] + "]"
        )
        return "independent_formula_candidate_unverified"
    cleaned.setdefault("unclear", []).append(
        "[UNCLEAR: wider-context formula reread could not identify a reliable expression.]"
    )
    return "no_context_candidate"


# CLIX_PRECISION_CONTEXT_V33
# Context is supporting evidence, never permission to rewrite image transcription.
def _v33_frequency_reference(cleaned, audit_status):
    """Extract an independently cross-checked *absolute-frequency* table, if any.

    Header provenance and model disagreement still matter; two model passes
    agreeing is not pixel verification. Never use cumulative / relative counts.
    """
    import re
    if audit_status not in (
        "two_model_passes_agree_not_pixel_verified",
        "data_rows_agree_header_unverified",
    ):
        return None
    rows = cleaned.get("structured_rows", [])
    if not isinstance(rows, list) or not (4 <= len(rows) <= 41):
        return None
    # V3.3.2: A model can omit a visibly present header even when two table
    # readings agree on the interval/count cells. Preserve this as an UNTYPED
    # two-column numeric series, NEVER as an established frequency table.
    # The graph-link stage below may provisionally classify it only when
    # the independently read GRAPH explicitly carries an FA/frequency label.
    headerless_pattern = re.compile(r"^\s*(\d{1,9})\s*[-–—]\s*(\d{1,9})\s*$")
    if all(isinstance(r, list) and len(r) == 2 and
           headerless_pattern.fullmatch(str(r[0])) and
           re.fullmatch(r"\d{1,7}", str(r[1]).strip()) for r in rows):
        entries, previous_end = [], None
        for row in rows:
            found = headerless_pattern.fullmatch(str(row[0]))
            low, high = map(int, found.groups())
            if low >= high or (previous_end is not None and low <= previous_end):
                return None
            entries.append({"interval": str(row[0]), "lower": low,
                            "upper": high, "table_frequency": int(str(row[1]).strip())})
            previous_end = high
        if not 3 <= len(entries) <= 40:
            return None
        return {"header": "[TABLE_HEADER_NOT_READ]", "header_missing": True,
                "rows": entries, "provenance": "audited_numeric_column_untyped"}

    header = rows[0]
    if not isinstance(header, list) or len(header) < 2:
        return None
    normalized = [re.sub(r"[^a-z0-9]+", "", str(h).lower()) for h in header]
    allowed = {"f", "fa", "fi", "freq", "frequency", "count", "counts", "number"}
    excluded = ("cum", "cumulative", "relative", "percent", "percentage", "rf", "pf")
    candidates = [i for i, key in enumerate(normalized) if key in allowed]
    if len(candidates) != 1:
        return None
    column = candidates[0]
    if any(part in normalized[column] for part in excluded):
        return None
    if not any(x in normalized[0] for x in ("class", "interval", "range", "group", "bin")):
        return None
    interval_pattern = re.compile(r"^\s*(\d{1,9})\s*[-–—]\s*(\d{1,9})\s*$")
    entries, previous_end = [], None
    for row in rows[1:]:
        if not isinstance(row, list) or len(row) <= column:
            return None
        match = interval_pattern.fullmatch(str(row[0]))
        value = str(row[column]).strip()
        if not match or not re.fullmatch(r"\d{1,7}", value):
            return None
        lo, hi = map(int, match.groups())
        if lo >= hi or (previous_end is not None and lo <= previous_end):
            return None
        entries.append({"interval": str(row[0]), "lower": lo, "upper": hi,
                        "table_frequency": int(value)})
        previous_end = hi
    if not 3 <= len(entries) <= 40:
        return None
    return {"header": str(header[column]), "rows": entries,
            "provenance": audit_status}


def _v332_graph_has_explicit_absolute_frequency_label(graph):
    """Fail closed when interpreting a headerless numeric table.

    Require an independently reported GRAPH label for absolute frequency.
    An x-axis match alone cannot distinguish FA from cumulative/relative data.
    This remains MODEL-DERIVED evidence, not pixel verification.
    """
    import re
    labels = graph.get("directly_visible", [])
    if not isinstance(labels, list):
        return False
    for claim in labels:
        claim = str(claim)
        low = claim.lower()
        if not any(marker in low for marker in (
            "labeled", "labelled", "label:", "title", "top of chart", "axis label"
        )):
            continue
        if re.search(r"\b(cumulative|relative|percentage|percent|cum\s*f|rf|pf)\b", low):
            continue
        if re.search(r"(?<![a-z])f[_\s-]?a(?![a-z])|\babsolute frequenc(?:y|ies)\b", low):
            return True
    return False


def _v33_axis_evidence(graph, table_reference):
    """Require observed x-axis class ticks before even suggesting a table link."""
    import re
    lines = graph.get("directly_visible", [])
    if not isinstance(lines, list):
        return None
    # This is based ONLY on image-derived graph claims, never on table values.
    axis_lines = [str(s) for s in lines if re.search(r"\b(x[\s-]*axis|horizontal\s+axis)\b", str(s), re.I)]
    if not axis_lines:
        return None
    ticks = []
    for line in axis_lines:
        ticks.extend(int(v) for v in re.findall(r"(?<!\d)\d{1,9}(?!\d)", line))
    if not ticks or ticks != sorted(set(ticks)):
        return None
    lower = [r["lower"] for r in table_reference["rows"]]
    matched = [value for value in lower if value in ticks]
    required = max(3, (len(lower) * 7 + 9) // 10)  # at least 70% of the class starts
    if len(matched) < required:
        return None
    # If n+1 class-boundary ticks exist they also corroborate bin layout,
    # but they still cannot verify individual bar numbers or handwriting.
    return {"x_axis_ticks_from_graph": ticks,
            "matching_class_starts": matched,
            "class_count_from_table": len(lower),
            "matched_count": len(matched),
            "required_count": required}


_V33_GRAPH_CONTEXT_PROMPT = r"""
Compare this photographed histogram with the separately transcribed table below.
Inspect GRAPH pixels first; the table is context, not proof of a graph label.
Check x-axis intervals, the graph's measurement type, and relative bar heights.
Different charts can share x-axis classes; do not assume they are the same data.
A handwritten shape may resemble either a letter or a digit: use visual shape
and chart context together, but NEVER substitute letters into digits globally.
Never report a frequency copied from the table as independently read on the graph.
If the plotted values or chart type cannot be checked, answer uncertain.

Return ONLY concise JSON with these fields:
{
  "same_dataset": "yes|no|uncertain",
  "graph_measure": "absolute_frequency|relative_frequency|cumulative_frequency|other|unknown",
  "height_pattern": "consistent|contradictory|unassessable",
  "visual_evidence": [],
  "conflicts": [],
  "ambiguous_labels": []
}
At most TWO short items per list. No repeated explanations.
Visual evidence must describe the GRAPH, not simply repeat table entries.

Separately transcribed TABLE evidence (not visually verified graph labels):
"""


# CLIX_PRECISION_GRAPH_CONTEXT_V333

def _v333_partition_model_conflicts(messages, reference):
    """Split Qwen's false *numeric mismatch* claims from genuine/unverified conflicts.

    A graph value claimed by Qwen is NOT verified merely because it equals a
    table value. This function detects logically impossible '6 differs from 6'
    claims; it does not read the original pixels or resolve ambiguities.
    """
    import re
    pattern = re.compile(
        r"^Bar over\s+(\d+)\s*[-–]\s*(\d+)\s+has graph label "
        r"['\"](\d+)['\"]\s+but table shows ['\"](\d+)['\"] "
        r"for this class,\s*matching table\s*\.?$", re.IGNORECASE
    )
    table = {}
    for row in reference.get("rows", []):
        m = re.fullmatch(r"\s*(\d+)\s*[-–]\s*(\d+)\s*", str(row.get("interval", "")))
        try:
            frequency = int(row.get("table_frequency"))
        except (ValueError, TypeError):
            continue
        if m:
            table[int(m.group(1))] = (int(m.group(2)), frequency)
    mislabeled, unresolved = [], []
    for message in messages:
        match = pattern.fullmatch(str(message).strip())
        if match:
            start, end, graph_value, table_value = map(int, match.groups())
            expected = table.get(start)
            if (expected is not None and end in (expected[0], expected[0] + 1)
                    and graph_value == table_value == expected[1]):
                mislabeled.append(str(message))
                continue
        unresolved.append(str(message))
    return mislabeled, unresolved


def _v333_tentative_graph_link(graph_cleaned, reference, axis_evidence):
    """Permit *suggestions*, never assertion of graph transcription."""
    import re
    if not isinstance(axis_evidence, dict):
        return False
    count = axis_evidence.get("class_count_from_table")
    matched = axis_evidence.get("matched_count")
    required = axis_evidence.get("required_count")
    if not all(type(v) is int for v in (count, matched, required)):
        return False
    if count < 5 or matched != count or matched < required:
        return False
    if len(reference.get("rows", [])) != count:
        return False
    claims = graph_cleaned.get("directly_visible", [])
    if not isinstance(claims, list):
        return False
    text = " ".join(str(x) for x in claims)
    # Avoid applying FA table frequencies to relative or cumulative graphs.
    if re.search(r"\b(?:cumulative|cum\.?\s*f|relative\s+frequency)\b", text, re.I):
        return False
    return bool(re.search(r"\bF[_\s]*A\b|\babsolute\s+frequency\b", text, re.I))

def _v33_graph_context(crop, graph_cleaned, reference, axis_evidence):
    """Ask Qwen for a *relationship* assessment, not replacement transcription."""
    context = {
        "table_frequency_source": "two_vision_passes_not_pixel_verified",
        "table_header": reference["header"],
        "rows": [{"interval": r["interval"], "frequency": r["table_frequency"]}
                 for r in reference["rows"]],
        "prior_graph_axis_evidence": axis_evidence,
    }
    prompt = _V33_GRAPH_CONTEXT_PROMPT + __import__("json").dumps(context, ensure_ascii=False)
    try:
        model = _ask(crop, prompt, num_predict=420)
    except Exception as exc:
        return {"status": "context_request_failed", "detail": str(exc)[:200],
                "candidates": [], "visual_evidence": [], "conflicts": []}
    obj = model.get("parsed")
    if not isinstance(obj, dict) or model.get("done_reason") != "stop":
        return {"status": "model_reply_unusable", "candidates": [],
                "visual_evidence": [], "conflicts": []}
    same = str(obj.get("same_dataset", "uncertain")).lower().strip()
    measure = str(obj.get("graph_measure", "unknown")).lower().strip()
    height = str(obj.get("height_pattern", "unassessable")).lower().strip()
    evidence = [str(x)[:240] for x in obj.get("visual_evidence", [])[:12]] if isinstance(obj.get("visual_evidence"), list) else []
    conflicts = [str(x)[:240] for x in obj.get("conflicts", [])[:12]] if isinstance(obj.get("conflicts"), list) else []
    ambiguous = [str(x)[:120] for x in obj.get("ambiguous_labels", [])[:12]] if isinstance(obj.get("ambiguous_labels"), list) else []
    # V3.3.3: deterministic validation of Qwen's numeric 'conflicts'.
    mislabeled_model_conflicts, unresolved_conflicts = _v333_partition_model_conflicts(
        conflicts, reference
    )
    conflicts = unresolved_conflicts
    # Qwen can simultaneously say 'uncertain/contradictory' and cite equal
    # numbers as conflicts. Such evidence MAY support a contextual suggestion,
    # never a verified visual transcription or a definitive graph match.
    if (same == "uncertain" and measure == "absolute_frequency"
            and height in ("contradictory", "unassessable")
            and mislabeled_model_conflicts and not unresolved_conflicts
            and _v333_tentative_graph_link(graph_cleaned, reference, axis_evidence)):
        candidates = [{"interval": r["interval"],
                       "suggested_frequency": r["table_frequency"],
                       "source": "TABLE_CONTEXT_SUGGESTION_NOT_GRAPH_READING",
                       "handwritten_graph_value": "UNVERIFIED"}
                      for r in reference["rows"]]
        return {"status": "tentative_context_from_table_model_self_conflict",
                "same_dataset": same, "measure": measure,
                "height_pattern": height, "candidates": candidates,
                "visual_evidence": evidence, "conflicts": unresolved_conflicts,
                "misclassified_model_conflicts": mislabeled_model_conflicts,
                "ambiguous_labels": ambiguous,
                "warning": "Graph bar values are TABLE-derived hypotheses; independent graph pixel reading remains unverified."}
    if same != "yes" or measure != "absolute_frequency" or height != "consistent" or conflicts:
        return {"status": "relationship_unverified", "same_dataset": same,
                "measure": measure, "height_pattern": height, "candidates": [],
                "visual_evidence": evidence, "conflicts": conflicts,
                "ambiguous_labels": ambiguous}
    # Explicitly NEVER insert these into DIRECTLY_VISIBLE_JSON.
    candidates = [{"interval": r["interval"], "suggested_frequency": r["table_frequency"],
                   "source": "LINKED_TABLE_CONTEXT_NOT_GRAPH_TRANSCRIPTION",
                   "handwritten_graph_value": "UNVERIFIED"}
                  for r in reference["rows"]]
    return {"status": "context_supported_model_derived_not_pixel_verified",
            "same_dataset": same, "measure": measure, "height_pattern": height,
            "candidates": candidates, "visual_evidence": evidence,
            "conflicts": conflicts, "ambiguous_labels": ambiguous}


def _v33_offline_tests():
    base = {"structured_rows": [["Class", "FA"], ["800 - 999", "1"],
                                ["1000 - 1199", "3"], ["1200 - 1399", "6"],
                                ["1400 - 1599", "10"]]}
    ref = _v33_frequency_reference(base, "data_rows_agree_header_unverified")
    assert ref and [r["table_frequency"] for r in ref["rows"]] == [1, 3, 6, 10]
    graph = {"directly_visible": ["X-axis labeled: 800, 1000, 1200, 1400, 1600", "label b"]}
    assert _v33_axis_evidence(graph, ref) is not None
    assert _v33_axis_evidence({"directly_visible": ["Y-axis: 800, 1000, 1200, 1400"]}, ref) is None
    assert _v33_axis_evidence({"directly_visible": ["X-axis: 90, 100, 110"]}, ref) is None
    assert _v33_frequency_reference({"structured_rows": [["Class", "Cum F"],
           ["800 - 999", "1"], ["1000 - 1199", "4"], ["1200 - 1399", "10"]]},
           "data_rows_agree_header_unverified") is None
    assert _v33_frequency_reference(base, "conflict") is None
    assert "label b" in graph["directly_visible"]
    # V3.3.2 safety regression: headerless is untyped, still auditable.
    missing_header = {"structured_rows": [["800 - 999", "1"], ["1000 - 1199", "3"],
                                          ["1200 - 1399", "6"], ["1400 - 1599", "10"],
                                          ["1600 - 1799", "7"], ["1800 - 1999", "2"],
                                          ["2000 - 2199", "1"]]}
    headless = _v33_frequency_reference(missing_header,
                  "two_model_passes_agree_not_pixel_verified")
    assert headless and headless["header_missing"] is True
    assert [r["table_frequency"] for r in headless["rows"]] == [1,3,6,10,7,2,1]
    assert _v33_axis_evidence({"directly_visible": [
        "X-axis labeled with values: 800, 1000, 1200, 1400, 1600, 1800, 2000, 2200",
        "Top of chart labeled 'F_A'", "Right side has 'F.' and '①'"
    ]}, headless) is not None
    assert _v332_graph_has_explicit_absolute_frequency_label({"directly_visible": [
        "Top of chart labeled 'F_A'", "X-axis labeled: 800 1000"]})
    for other_title in ("Top of chart labeled 'Cum F'", "Y-axis labeled 'RF'",
                        "Top of chart labeled 'PF'", "X-axis labeled: 800, 1000"):
        assert not _v332_graph_has_explicit_absolute_frequency_label({
            "directly_visible": [other_title]})
    assert _v33_frequency_reference(missing_header, "conflict") is None
    bad = {"structured_rows": [["800 - 999", "1"], ["1000 - 1199", "[UNCLEAR]"],
                               ["1200 - 1399", "6"]]}
    assert _v33_frequency_reference(bad, "two_model_passes_agree_not_pixel_verified") is None
    assert _v33_frequency_reference({"structured_rows": [["Class", "Cum F"],
           ["800 - 999", "1"], ["1000 - 1199", "4"], ["1200 - 1399", "10"]]},
           "two_model_passes_agree_not_pixel_verified") is None
    return True


def analyze_image(image_path, base_description="", ocr_text=""):
    """Return append-only Markdown report. Never edits prior transcription."""
    if not should_run(base_description):
        return ""
    path = Path(image_path)
    if not path.is_file():
        return ""

    with Image.open(path) as src:
        image = ImageOps.exif_transpose(src).convert("RGB")
        detector_result = _ask(image, DETECT_PROMPT, num_predict=650)
        detector = detector_result.get("parsed")
        regions = normalize_regions(detector)
        regions, edge_audit_status = _edge_graph_audit(image, regions)
        # A negative Qwen edge scan does not imply that no cropped graph exists.
        # Geometry is independent candidate evidence; never authoritative.
        regions, geometry_status = _add_geometry_candidate(image, regions)

        lines = [
            "PRECISION_REGION_ANALYSIS_START",
            "Status: MODEL_DERIVED_NOT_PIXEL_VERIFIED",
            "Rule: directly_visible / computed_or_inferred / unclear are kept separate.",
            "Rule: this block never overwrites OCR or the main Qwen description.",
            "Source: " + path.name,
            "Detector done_reason: " + str(detector_result.get("done_reason")),
            "Regions selected: " + str(len(regions)),
            "Right-edge graph audit: " + edge_audit_status,
            "Geometry secondary-graph audit: " + geometry_status,
        ]

        if isinstance(detector, dict):
            global_unclear = detector.get("global_unclear")
            if isinstance(global_unclear, list) and global_unclear:
                lines.append("Detector global unclear: " + json.dumps(global_unclear[:20], ensure_ascii=False))

        if not regions:
            lines += [
                "UNCLEAR: detector returned no valid zoom regions.",
                "PRECISION_REGION_ANALYSIS_END",
            ]
            return "\n".join(lines)

        # v3.3: only audited absolute-frequency tables may support graph context.
        frequency_references = []
        for i, region in enumerate(regions, 1):
            crop_bbox = _expanded_crop_bbox(region)
            crop = _crop(image, crop_bbox)
            result = _ask(crop, TYPE_PROMPTS[region["type"]], num_predict=900)
            cleaned = _clean_region_result(result.get("parsed"), region["type"])
            table_audit_status = "not_applicable"
            if region["type"] == "table" and TABLE_AUDIT_ENABLED:
                # Independent second vision pass; label alignment is verified only
                # by disagreement detection, NEVER by arithmetic or model consensus.
                check = _ask(crop, TABLE_AUDIT_PROMPT, num_predict=1100)
                second = _clean_region_result(check.get("parsed"), "table")
                cleaned, table_audit_status = _crosscheck_table(cleaned, second)
                if check.get("done_reason") != "stop":
                    cleaned["unclear"].append("[UNCLEAR: table audit second pass did not end with stop.]")
                    table_audit_status = "incomplete"
                ref = _v33_frequency_reference(cleaned, table_audit_status)
                if ref is not None:
                    ref["bbox"] = list(region["bbox"])
                    frequency_references.append(ref)
            graph_consistency = "not_applicable"
            stage5_graph_count_audit = "not_applicable"
            stage5_formula_context_audit = "not_applicable"
            if result.get("done_reason") != "stop":
                cleaned["unclear"].append(
                    "[UNCLEAR: zoomed region response did not finish normally; "
                    "output may be truncated or incomplete.]"
                )
            if region["type"] == "formula":
                suspicious, mark_status = _stage5_formula_terminal_guard(cleaned)
                stage5_formula_context_audit = (
                    mark_status + "; " +
                    _stage5_formula_prefix_second_opinion(crop, cleaned, suspicious, _ask)
                )
            # v3.3: use independent table evidence for plausibility, not replacement OCR.
            graph_context = {"status": "not_applicable", "candidates": []}
            if region["type"] == "graph":
                graph_consistency = _guard_graph_bar_claims(cleaned)
                withheld, stage5_graph_count_audit = _stage5_clip_graph_count(cleaned, region)
                if withheld:
                    stage5_graph_count_audit += "; " + _stage5_graph_count_second_opinion(
                        crop, cleaned, withheld, _ask
                    )
                graph_context = {"status": "no_safe_table_link", "candidates": []}
                for ref in frequency_references:
                    tb, gb = ref["bbox"], region["bbox"]
                    # V3.3.2: Without a table header, the numeric column is
                    # UNTYPED. Only explicitly labeled FA graphs can use it
                    # as provisional context; other graphs must not inherit it.
                    if ref.get("header_missing") and not _v332_graph_has_explicit_absolute_frequency_label(cleaned):
                        continue
                    if gb[0] < tb[2] - 40 or gb[0] > tb[2] + 600:
                        continue
                    if min(tb[3], gb[3]) <= max(tb[1], gb[1]):
                        continue
                    axis = _v33_axis_evidence(cleaned, ref)
                    if axis is None:
                        continue
                    graph_context = _v33_graph_context(crop, cleaned, ref, axis)
                    graph_context["axis_evidence"] = axis
                    graph_context["table_header_evidence"] = (
                        "MISSING_HEADER_GRAPH_FA_LABEL_MODEL_DERIVED"
                        if ref.get("header_missing") else "TABLE_HEADER_MODEL_DERIVED"
                    )
                    if ref.get("header_missing"):
                        graph_context["table_column_warning"] = (
                            "Header was not read; values are TWO-PASS AUDITED "
                            "NUMERIC COLUMN, inferred as FA only from graph "
                            "label and context. Not direct graph transcription."
                        )
                    break
            if region["uncertain"] and not cleaned["unclear"]:
                # Do not fabricate a supposedly unreadable individual digit.
                cleaned["unclear"].append(
                    "[UNCLEAR: detector flagged uncertainty; the reread did not isolate a specific unclear item. Review original pixels.]"
                )
            if region["type"] in ("formula", "graph") and region["bbox"][2] >= 980:
                cleaned["cropped_edges"].append(
                    "[CROPPED: content at right photo boundary; continuation outside image is unavailable.]"
                )
            lines += [
                "",
                "### Precision region %d" % i,
                "Type: " + region["type"],
                "BBox_0_1000: " + json.dumps(region["bbox"]),
                "Expanded_crop_bbox_0_1000: " + json.dumps(crop_bbox),
                "Detector_uncertain: " + str(region["uncertain"]),
                "Detector_reason: " + region["reason"],
                "Reread_done_reason: " + str(result.get("done_reason")),
                "Table_crosscheck: " + table_audit_status,
                "Graph_consistency: " + graph_consistency,
                "Stage5_graph_count_audit: " + stage5_graph_count_audit,
                "Stage5_formula_context_audit: " + stage5_formula_context_audit,
                "Graph_table_context_status: " + str(graph_context.get("status")),
                "CONTEXTUAL_GRAPH_RECONSTRUCTION_JSON: " + json.dumps(graph_context, ensure_ascii=False),
                "Rule: contextual candidates are NOT visual graph transcriptions or verified bar labels.",
                "DIRECTLY_VISIBLE_JSON: " + json.dumps(cleaned["directly_visible"], ensure_ascii=False),
                "STRUCTURED_ROWS_JSON: " + json.dumps(cleaned["structured_rows"], ensure_ascii=False),
                "COMPUTED_OR_INFERRED_JSON: " + json.dumps(cleaned["computed_or_inferred"], ensure_ascii=False),
                "UNCLEAR_JSON: " + json.dumps(cleaned["unclear"], ensure_ascii=False),
                "CROPPED_EDGES_JSON: " + json.dumps(cleaned["cropped_edges"], ensure_ascii=False),
            ]

        lines.append("PRECISION_REGION_ANALYSIS_END")
        return "\n".join(lines)


def _self_test():
    assert should_run("Whiteboard with a table and graph")
    assert not should_run("portrait photo outdoors")
    assert _bbox([0,0,1000,1000]) == [0.0,0.0,1000.0,1000.0]
    assert _bbox([10,10,10,20]) is None
    example_table = {"type":"table", "bbox":[37.0,256.0,300.0,690.0]}
    assert _expanded_crop_bbox(example_table)[2] >= 490.0
    example_chart = {"type":"graph", "bbox":[390.0,256.0,780.0,590.0]}
    assert _expanded_crop_bbox(example_chart)[2] >= 840.0
    # Stage 5: keep context to the LEFT of right-side formula boxes.
    formula = {"type":"formula", "bbox":[780.,660.,999.,760.]}
    assert _expanded_crop_bbox(formula)[0] <= 675.0
    assert _expanded_crop_bbox(formula)[1] < 660.0
    edge = {"type":"graph", "bbox":[800.,450.,1000.,700.]}
    right = {"directly_visible":["Bar chart with three bars", "Axis visible"], "unclear":[]}
    withheld, outcome = _stage5_clip_graph_count(right, edge)
    assert outcome == "cropped_count_claims_withheld" and len(withheld) == 1
    assert "Bar chart with three bars" not in right["directly_visible"]
    assert "Axis visible" in right["directly_visible"]
    assert any("three bars" in t for t in right["unclear"])
    uncut = {"directly_visible":["Bar chart with three bars"], "unclear": []}
    assert _stage5_clip_graph_count(uncut, {"bbox":[100,100,500,500]})[0] == []
    assert uncut["directly_visible"] == ["Bar chart with three bars"]
    formula_claim = {"directly_visible":["RF = -", "x = -2"], "unclear":[]}
    guarded, _ = _stage5_formula_terminal_guard(formula_claim)
    assert guarded == ["RF = -"]
    assert formula_claim["directly_visible"] == ["RF = [UNCLEAR]", "x = -2"]
    def second_graph(image, prompt, num_predict=0):
        return {"parsed":{"visible_bars":2, "chart_fully_in_frame":False,
                          "reason":"two visible rectangles"}, "done_reason":"stop"}
    assert _stage5_graph_count_second_opinion(None,right,withheld,second_graph) == "second_model_visible_count_hypothesis"
    assert any("2 VISIBLE" in t for t in right["unclear"])
    def second_formula(image, prompt, num_predict=0):
        return {"parsed":{"visible_expression":"Cum RF = [UNCLEAR]"}, "done_reason":"stop"}
    assert _stage5_formula_prefix_second_opinion(None,formula_claim,guarded,second_formula) == "independent_formula_candidate_unverified"
    assert any("Cum RF" in t for t in formula_claim["unclear"])
    sample = {
        "regions": [
            {"type":"graph","bbox":[10,10,500,500],"uncertain":True,"reason":"handwritten"},
            {"type":"graph","bbox":[20,20,490,490],"uncertain":False,"reason":"duplicate"},
            {"type":"formula","bbox":[500,10,990,400],"uncertain":True,"reason":"tiny"},
        ]
    }
    result = normalize_regions(sample)
    assert len(result) == 2
    assert {x["type"] for x in result} == {"graph","formula"}
    a={"structured_rows":[["800 - 999","1"],["1000 - 1199","7"]],"unclear":[]}
    b={"structured_rows":[["800-999","1"],["1000–1199","3"]],"unclear":[]}
    verified,status=_crosscheck_table(a,b)
    assert verified["structured_rows"][0][1]=="1"
    assert verified["structured_rows"][1][1]=="[UNCLEAR]"
    assert status == "conflict"
    assert _v33_offline_tests()
    return True
