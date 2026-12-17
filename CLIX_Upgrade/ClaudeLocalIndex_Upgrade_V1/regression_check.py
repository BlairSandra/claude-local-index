# -*- coding: utf-8 -*-
"""Regression check of structured export parsing; does NOT assert pixel-level accuracy."""
import argparse
import json
from pathlib import Path

KNOWN = {
    "photo_2026-10-10_05-34-33.jpg": "Histogram + 2nd partial chart",
    "photo_2026-10-10_08-19-57.jpg": "Colored contingency table",
    "photo_2026-09-21_17-25-04.jpg": "University study plan",
}


def run(root: Path):
    docs = {}
    for file in (root / "StructuredIndex").glob("*.json"):
        data = json.loads(file.read_text(encoding="utf-8-sig"))
        if data.get("source_image_name"):
            docs[data["source_image_name"]] = data
    checks = []
    def record(name, ok, detail):
        checks.append((name, "PASS" if ok else "FAIL", detail))

    histogram = docs.get("photo_2026-10-10_05-34-33.jpg")
    if histogram:
        freq = next((t for t in histogram["tables"] if t["kind"] == "class_frequency"), None)
        record("Histogram frequency row extraction", bool(freq and freq["row_count"] == 7), "7 intervals must survive text-to-structure")
        record("Both diagrams described", len(histogram["graphs_diagrams"]) == 2, "Do not lose cropped second graph")
        if freq:
            record("Expected model row values preserved", [r["cells"][1] for r in freq["rows"]] == ["1","3","6","10","7","2","1"], "Model-derived; compare to pixels separately")
    else:
        record("Histogram source exists", False, "No file found in StructuredIndex")

    colored = docs.get("photo_2026-10-10_08-19-57.jpg")
    if colored:
        described = next((t for t in colored["tables"] if t["kind"] == "described_contingency_table"), None)
        record("Contingency table preserves 4 row labels", bool(described and described["row_count"] == 4), "Do not validate colored percentages from model claims")
        record("Overconfident handwritten text flagged", "OVERCONFIDENT_HANDWRITING_UNCERTAINTY_NONE" in colored["quality_warnings"], "Forces review of original if numerics matter")
    else:
        record("Colored table source exists", False, "No file found in StructuredIndex")

    curriculum = docs.get("photo_2026-09-21_17-25-04.jpg")
    if curriculum:
        classes = next((t for t in curriculum["tables"] if t["kind"] == "academic_course_table"), None)
        record("All 26 courses preserved from model description", bool(classes and classes["row_count"] == 26), "Not an original-pixel verification")
        record("OCR/Qwen text discrepancies preserved", len(curriculum["ocr_vision_conflicts"]) >= 3, "Includes Group III vs I confusion")
    else:
        record("Curriculum source exists", False, "No file found in StructuredIndex")

    for name, status, detail in checks:
        print(status, name, "|", detail)
    print(f"REGRESSION: {sum(s == 'PASS' for _,s,_ in checks)}/{len(checks)} checks passed")
    print("WARNING: These are parser-regression checks; they cannot certify photo transcription accuracy or token billing.")
    return 0 if all(s == "PASS" for _,s,_ in checks) else 1

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", type=Path, default=Path(r"G:\Мой диск\ClaudeLocalIndex"))
    args = ap.parse_args()
    raise SystemExit(run(args.root))
