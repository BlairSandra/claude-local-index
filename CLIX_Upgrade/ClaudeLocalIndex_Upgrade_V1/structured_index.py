# -*- coding: utf-8 -*-
"""ClaudeLocalIndex additive structured sidecar builder (v1.0).

Does not import, alter, or control watcher.py, Cloud MCP, or Ollama.
Only processes exported image Markdown, preserving source uncertainty.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

VERSION = "1.0.0"
EXTS = r"jpg|jpeg|png|webp|bmp|tif|tiff"
NAME_RE = re.compile(rf"^(?P<source>.+\.(?:{EXTS}))__(?P<export>[0-9a-f]{{10,40}})__part_(?P<part>\d+)_of_(?P<total>\d+)\.md$", re.I)
SECTION_KEYS = [
    "IMAGE_TYPE", "LAYOUT", "TEXT_AND_TABLES", "FORMULAS", "GRAPHS_AND_DIAGRAMS",
    "OTHER_VISUAL_DETAILS", "UNCLEAR_OR_CROPPED", "SEARCH_KEYWORDS",
]
FIELD_RE = re.compile(r"^\s*(%s):\s*(.*)$" % "|".join(SECTION_KEYS), re.M)
COURSE_RE = re.compile(r"^(?:[A-Z]{2,5}\d[\d.]*(?:[-.]\d+)?|(?:GE|ME)-\d+|MPU\d+(?:\.\d+)?)$", re.I)
FORMULA_PERCENT_RE = re.compile(r"(?<!\d)(\d{1,5})\s*/\s*(\d{1,5})\s*(?:x|×|\*)\s*100\s*=\s*(\d+(?:[.,]\d+)?)\b", re.I)


def read_utf8(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig", errors="replace")


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def atomic_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as writer:
            writer.write(text)
            writer.flush()
            os.fsync(writer.fileno())
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def block(text: str, start: str, end: str) -> str:
    match = re.search(rf"(?m)^{re.escape(start)}\s*\r?\n(.*?)(?:\r?\n){re.escape(end)}\s*$", text, re.S)
    return match.group(1).strip() if match else ""


def sections_from_vision(vision: str) -> dict[str, str]:
    text = re.sub(r"(?m)^\s*```(?:markdown)?\s*$", "", vision).strip()
    found = list(FIELD_RE.finditer(text))
    out: dict[str, str] = {key: "" for key in SECTION_KEYS}
    for i, hit in enumerate(found):
        stop = found[i+1].start() if i + 1 < len(found) else len(text)
        rest = text[hit.end():stop].strip()
        out[hit.group(1)] = "\n".join(piece for piece in [hit.group(2).strip(), rest] if piece).strip()
    return out


def split_lines(value: str) -> list[str]:
    return [line.strip() for line in value.splitlines() if line.strip()]


def extract_tables(value: str, raw_ocr: str) -> list[dict[str, Any]]:
    tables: list[dict[str, Any]] = []
    lines = split_lines(value)
    pipe_lines = [line for line in lines if line.count("|") >= 2 and not line.startswith("|")]
    if pipe_lines:
        rows = []
        for line in pipe_lines:
            cells = [cell.strip() for cell in line.split("|")]
            if len(cells) == 5 and COURSE_RE.fullmatch(cells[0]):
                rows.append({"cells": cells, "bbox": None, "evidence": "qwen_description_not_pixel_verified"})
        if rows:
            tables.append({
                "kind": "academic_course_table", "column_headers": ["Code", "Course", "Category", "Cr", "How I register"],
                "rows": rows, "row_count": len(rows), "bbox": None,
                "notes": "Descriptions are model-derived; OCR conflicts and source pixels take precedence.",
            })

    classes = re.search(r"Class intervals\s*:\s*((?:\n[ \t]*-[ \t]*\d+[ \t]*-[ \t]*\d+[ \t]*){2,})", value, re.I)
    freqs = re.search(r"Frequency values[^:]*:\s*((?:\n[ \t]*-[ \t]*\d+[ \t]*){2,})", value, re.I)
    if classes and freqs:
        intervals = re.findall(r"(?m)^[ \t]*-[ \t]*(\d+)[ \t]*-[ \t]*(\d+)[ \t]*$", classes.group(1))
        values = re.findall(r"(?m)^[ \t]*-[ \t]*(\d+)[ \t]*$", freqs.group(1))
        if intervals and len(intervals) == len(values):
            tables.append({
                "kind": "class_frequency", "column_headers": ["Class", "FA"],
                "rows": [
                    {"cells": [f"{a}–{b}", n], "bbox": None, "evidence": "qwen_positional_alignment_unverified"}
                    for (a,b), n in zip(intervals, values)
                ],
                "row_count": len(values), "bbox": None,
                "notes": "Row association based on model description, not original cell geometry.",
            })

    row_labels = re.findall(r'(?m)^\s*Row\s+["\']([^"\']+)["\']\s*:', value)
    if row_labels:
        tables.append({
            "kind": "described_contingency_table", "column_headers": [],
            "row_labels": row_labels, "row_count": len(row_labels),
            "rows": [], "raw_table_description": value, "bbox": None,
            "notes": "Cell values intentionally not promoted to verified data. Check original pixels.",
        })

    if not tables and value.strip() and value.strip().lower() not in {"none", "none."}:
        tables.append({
            "kind": "unparsed_table_or_text", "rows": [], "row_count": 0,
            "raw_table_description": value, "bbox": None,
            "notes": "Cannot reliably infer row/column structure; retain source text.",
        })
    return tables


def extract_graphs(text: str) -> list[dict[str, Any]]:
    if not text or text.strip().lower() in {"none", "none."}:
        return []
    headings = list(re.finditer(r"(?mi)^\s*-\s*Section\s+([^\r\n:]+):\s*([^\r\n]*)", text))
    if not headings:
        return [{"kind": "diagram_or_graph", "description": text, "bbox": None, "axes": None,
                 "data_points": None, "status": "model_description_unverified"}]
    result = []
    for i, match in enumerate(headings):
        end = headings[i+1].start() if i + 1 < len(headings) else len(text)
        body = text[match.start():end].strip()
        bars = re.findall(r"(?mi)^\s*-\s*Bar\s+(\d+)\s*:\s*height\s+(\d+(?:\.\d+)?)", body)
        xaxis = re.search(r"(?mi)^\s*-\s*X-axis\s*:\s*(.+)$", body)
        result.append({
            "kind": "histogram_or_bar_chart" if re.search(r"histogram|bar chart|bars", body, re.I) else "graph_or_diagram",
            "section": match.group(1).strip(), "description": body, "bbox": None,
            "axes": {"x": xaxis.group(1).strip() if xaxis else None, "y": None},
            "bar_heights_described": [{"bar": int(i), "value": float(v) if "." in v else int(v)} for i, v in bars],
            "status": "model_description_unverified", "cropped": bool(re.search(r"partial|cropp|cut off", body, re.I)),
        })
    return result


def extract_conflicts(text: str) -> list[dict[str, str]]:
    blob = block(text, "VISUAL_CROSSCHECK_START", "VISUAL_CROSSCHECK_END")
    if not blob:
        return []
    chunks = re.split(r"(?m)^###\s+Conflict\s+\d+\s*$", blob)[1:]
    out = []
    for chunk in chunks:
        vals = {}
        for key in ("OCR", "Vision", "Crop reread", "Status"):
            m = re.search(rf"(?m)^{re.escape(key)}:\s*(.*)$", chunk)
            if m:
                vals[key.lower().replace(" ", "_")] = m.group(1).strip()
        if vals:
            vals["verification"] = "UNVERIFIED_CONFLICT"
            out.append(vals)
    return out


def audit_issues(sections: dict[str,str], text: str, tables: list, graphs: list, conflicts: list) -> list[str]:
    warnings = []
    if not sections["IMAGE_TYPE"]:
        warnings.append("MISSING_IMAGE_TYPE")
    if not sections["TEXT_AND_TABLES"] and not sections["GRAPHS_AND_DIAGRAMS"]:
        warnings.append("NO_STRUCTURED_VISUAL_DESCRIPTION")
    if conflicts:
        warnings.append(f"OCR_VISION_CONFLICTS:{len(conflicts)}")
    unclear = sections["UNCLEAR_OR_CROPPED"].strip().lower()
    if unclear in {"none", "none."} and re.search(r"handwritten|whiteboard|hand-drawn", sections["IMAGE_TYPE"], re.I) and re.search(r"\d\s*/\s*\d|%|percent", sections["TEXT_AND_TABLES"] + sections["FORMULAS"], re.I):
        warnings.append("OVERCONFIDENT_HANDWRITING_UNCERTAINTY_NONE")
    for raw in (sections["TEXT_AND_TABLES"], sections["FORMULAS"]):
        for a,b,out in FORMULA_PERCENT_RE.findall(raw):
            expected = (100 * int(a) / int(b)) if int(b) else float("inf")
            got = float(out.replace(",", "."))
            if abs(got - expected) > max(0.55, abs(expected) * 0.04):
                warnings.append(f"MATH_INCONSISTENCY:{a}/{b}x100={out}")
    if re.search(r"unclear|cropp|cut off|not visible|incomplete", " ".join(sections.values()), re.I):
        warnings.append("UNCERTAIN_OR_CROPPED_CONTENT_PRESENT")
    if len(sections["TEXT_AND_TABLES"]) > 20000:
        warnings.append("UNUSUALLY_LONG_MODEL_TABLE_OUTPUT")
    return list(dict.fromkeys(warnings))[:30]


def convert(md: Path, document_text: str) -> dict[str, Any]:
    match = NAME_RE.match(md.name)
    if not match:
        raise ValueError(f"Not image Markdown: {md.name}")
    source = match.group("source")
    vision = block(document_text, "DETAILED_VISUAL_DESCRIPTION_START", "DETAILED_VISUAL_DESCRIPTION_END")
    sections = sections_from_vision(vision)
    raw_ocr = document_text.split("## Extracted content\n", 1)[-1].split("VISUAL_DESCRIPTION_START", 1)[0].strip()
    tables = extract_tables(sections["TEXT_AND_TABLES"], raw_ocr)
    graphs = extract_graphs(sections["GRAPHS_AND_DIAGRAMS"])
    conflicts = extract_conflicts(document_text)
    formula_lines = [s for s in split_lines(sections["FORMULAS"]) if s.lower() not in {"none", "none visible.", "none."}]
    return {
        "schema_version": VERSION,
        "source_image_name": source,
        "source_index_markdown": md.name,
        "source_index_sha256": sha(document_text),
        "document_type": sections["IMAGE_TYPE"] or None,
        "layout_description": sections["LAYOUT"] or None,
        "tables": tables,
        "graphs_diagrams": graphs,
        "formulas": [{"model_text": line, "bbox": None, "status": "model_description_unverified"} for line in formula_lines],
        "unclear_or_cropped": sections["UNCLEAR_OR_CROPPED"] or None,
        "other_visual_details": sections["OTHER_VISUAL_DETAILS"] or None,
        "search_keywords": sections["SEARCH_KEYWORDS"] or None,
        "ocr_vision_conflicts": conflicts,
        "quality_warnings": audit_issues(sections, document_text, tables, graphs, conflicts),
        "verification": {
            "original_pixels_compared": False, "cell_coordinates_available": False,
            "meaning": "Structured extraction of existing OCR/Qwen Markdown ONLY. No new visual evidence. Model-only content is NOT verified as written on original pixels.",
        },
    }


def source_files(root: Path) -> list[Path]:
    # Do not scan all Drive documents and never traverse user's home recursively.
    candidates = [p for p in root.iterdir() if p.is_file() and NAME_RE.match(p.name)]
    # Keep the most recently exported copy of each original filename.
    newest = {}
    for file in candidates:
        name = NAME_RE.match(file.name).group("source")
        if name not in newest or file.stat().st_mtime_ns > newest[name].stat().st_mtime_ns:
            newest[name] = file
    return sorted(newest.values(), key=lambda x: x.name.casefold())


def sidecar_path(output: Path, md: Path) -> Path:
    tag = hashlib.sha1(md.name.encode("utf-8")).hexdigest()[:14]
    source = NAME_RE.match(md.name).group("source")
    safe = re.sub(r"[^\w.\-]+", "_", source, flags=re.UNICODE)[:110]
    return output / f"{safe}__{tag}.json"


def mini_summary(doc: dict[str,Any]) -> str:
    kinds = ", ".join(t["kind"] for t in doc["tables"])
    return f"table_types={kinds or 'none'}; graphs={len(doc['graphs_diagrams'])}; formulas={len(doc['formulas'])}; flags={len(doc['quality_warnings'])}"


def run(root: Path, report_path: Path | None = None) -> dict[str,Any]:
    if not root.is_dir():
        raise FileNotFoundError("Google Drive export directory not accessible: " + str(root))
    output = root / "StructuredIndex"
    output.mkdir(parents=True, exist_ok=True)
    files = source_files(root)
    changed, unchanged, docs, failures = 0, 0, [], []
    for md in files:
        try:
            content = read_utf8(md)
            doc = convert(md, content)
            path = sidecar_path(output, md)
            if path.exists():
                try:
                    previous = json.loads(read_utf8(path))
                    if previous.get("source_index_sha256") == doc["source_index_sha256"] and previous.get("schema_version") == VERSION:
                        unchanged += 1
                        docs.append(doc)
                        continue
                except (ValueError, OSError):
                    pass
            atomic_text(path, json.dumps(doc, ensure_ascii=False, indent=2) + "\n")
            changed += 1
            docs.append(doc)
        except Exception as exc:
            failures.append(f"{md.name}: {type(exc).__name__}: {exc}")

    # Separate, compact index for local sidecar readers. Existing VisualCatalog stays untouched.
    lines = ["# ClaudeLocalIndex StructuredIndex v1", "",
             "This supplemental index is not pixel-verified. Use source JPG via open_original_image for exact reproduction.", "",
             "Filename | Structured data | Description", "--- | --- | ---"]
    for d in docs:
        filename = d["source_image_name"].replace("|", "\\|")
        lines.append(f"{filename} | `{sidecar_path(output, Path(d['source_index_markdown'])).name}` | {mini_summary(d)}")
    new_catalog = "\n".join(lines) + "\n"
    catalog = output / "STRUCTURED_CATALOG.md"
    if not catalog.exists() or read_utf8(catalog) != new_catalog:
        atomic_text(catalog, new_catalog)

    totals = {
        "created_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "schema_version": VERSION, "root": str(root),
        "images": len(docs), "new_or_updated": changed, "unchanged": unchanged,
        "tables_parsed": sum(len(d["tables"]) for d in docs),
        "graphs_described": sum(len(d["graphs_diagrams"]) for d in docs),
        "conflicts_flagged": sum(len(d["ocr_vision_conflicts"]) for d in docs),
        "images_with_warnings": sum(bool(d["quality_warnings"]) for d in docs),
        "failures": failures,
        "limitations": ["Model text not pixel-verified", "No coordinates are available from current exports", "Cloud MCP search does not use StructuredIndex until separately integrated", "Token savings not measured"],
    }
    if report_path:
        atomic_text(report_path, json.dumps(totals, ensure_ascii=False, indent=2) + "\n")
    return totals


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(r"G:\Мой диск\ClaudeLocalIndex"))
    parser.add_argument("--once", action="store_true", help="Reserved: default is one safe scan")
    parser.add_argument("--report", type=Path, default=None)
    args = parser.parse_args()
    try:
        result = run(args.root, args.report or args.root / "StructuredIndex" / "LATEST_REPORT.json")
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if not result["failures"] else 2
    except Exception as exc:
        print("ERROR:", str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
