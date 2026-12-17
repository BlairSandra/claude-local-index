"""Offline, model-free regression tests for Stage 5 PrecisionGuard v1.

No image inference, downloads, cloud writes, or production code changes.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from PIL import Image


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to import {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run(patched: Path, structured_parser: Path | None = None) -> dict:
    p = _load(patched, "precision_stage5_test")
    assert p._self_test()
    tests = ["original_stage1_regressions", "formula_wider_context", "crop_right_graph_count", "bare_mark_guard", "independent_unverified_opinions"]

    for label in ("Bar chart with three bars", "Histogram contains 4 bars", "Five visible columns"):
        graph = {"directly_visible": [label, "Y axis is clear"], "unclear": []}
        withheld, status = p._stage5_clip_graph_count(graph, {"bbox": [800, 430, 1000, 730]})
        assert withheld == [label] and status == "cropped_count_claims_withheld"
        assert graph["directly_visible"] == ["Y axis is clear"]
        assert any(label in x for x in graph["unclear"])
    # Uncropped graph remains unchanged, even if count looks suspicious.
    graph = {"directly_visible": ["4 bars"], "unclear": []}
    p._stage5_clip_graph_count(graph, {"bbox": [10, 20, 500, 500]})
    assert graph["directly_visible"] == ["4 bars"]
    # Negative number must never be erased.
    math = {"directly_visible": ["x = -17", "y = -", "z = –"], "unclear": []}
    suspicious, _ = p._stage5_formula_terminal_guard(math)
    assert len(suspicious) == 2 and math["directly_visible"] == ["x = -17", "y = [UNCLEAR]", "z = [UNCLEAR]"]
    tests.extend(["varied_cropped_count_phrasing", "negative_number_preserved"])

    # Mock a full zoom pass without running Ollama, PaddleOCR or OpenCV.
    saved = (p._ask, p.EDGE_AUDIT_ENABLED, p.GEOMETRY_AUDIT_ENABLED, p.TABLE_AUDIT_ENABLED)
    p.EDGE_AUDIT_ENABLED = False
    p.GEOMETRY_AUDIT_ENABLED = False
    p.TABLE_AUDIT_ENABLED = False
    seen = []
    def fake_ask(image, prompt, num_predict=900):
        seen.append(prompt)
        if prompt == p.DETECT_PROMPT:
            data = {"regions": [
                {"type":"formula","bbox":[770,660,999,780],"uncertain":True,"reason":"handwriting"},
                {"type":"graph","bbox":[800,450,1000,690],"uncertain":True,"reason":"partial plot"}
            ]}
        elif prompt == p.TYPE_PROMPTS["formula"]:
            data = {"region_type":"formula","directly_visible":["RF = -"],"structured_rows":[],"unclear":[],"cropped_edges":[]}
        elif prompt == p._FORMULA_PREFIX_AUDIT_PROMPT:
            data = {"visible_expression":"Cum RF = [UNCLEAR]","unclear":[]}
        elif prompt == p.TYPE_PROMPTS["graph"]:
            data = {"region_type":"graph","directly_visible":["Bar chart with three bars", "The bars share a baseline"], "structured_rows":[],"unclear":[],"cropped_edges":[]}
        elif prompt == p._GRAPH_COUNT_AUDIT_PROMPT:
            data = {"visible_bars":2,"chart_fully_in_frame":False,"reason":"two complete rectangular shapes"}
        else:
            raise AssertionError("Unexpected mock prompt")
        return {"parsed":data,"done_reason":"stop","seconds":0,"raw":json.dumps(data)}
    p._ask = fake_ask
    with TemporaryDirectory(prefix="stage5_precision_offline_") as folder:
        image_path = Path(folder) / "test.png"
        Image.new("RGB", (1056, 1408), color="white").save(image_path)
        report = p.analyze_image(image_path,"handwritten formula graph")
        assert report.count("### Precision region") == 2
        assert "Bar chart with three bars" in report
        assert "Stage5_graph_count_audit: cropped_count_claims_withheld; second_model_visible_count_hypothesis" in report
        assert "Stage5_formula_context_audit: terminal_stroke_withheld; independent_formula_candidate_unverified" in report
        assert "Cum RF = [UNCLEAR]" in report and "RF = [UNCLEAR]" in report
        assert all(prompt in seen for prompt in (p._FORMULA_PREFIX_AUDIT_PROMPT,p._GRAPH_COUNT_AUDIT_PROMPT))
        if structured_parser:
            s = _load(structured_parser, "structured_stage5_test")
            data = s.build_index(report)
            assert data["parser_warnings"] == [], data["parser_warnings"]
            assert data["summary"]["formulas"] == 1 and data["summary"]["graphs"] == 1
            assert any("Cum RF" in item for item in data["uncertainties"][-1]["detail"].splitlines()) or any("Cum RF" in item["detail"] for item in data["uncertainties"])
            assert not any("three bars" in entry for entry in data["graphs"][0]["model_reported_directly_visible"])
            tests.append("stage2_structured_index_parser_compatibility")
    p._ask, p.EDGE_AUDIT_ENABLED, p.GEOMETRY_AUDIT_ENABLED, p.TABLE_AUDIT_ENABLED = saved
    tests.append("mock_full_precision_pipeline")
    return {"tests":tests,"result":"PASS"}


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--patched", type=Path, default=Path(__file__).with_name("precision_regions.py"))
    parser.add_argument("--structured", type=Path)
    args = parser.parse_args()
    result = run(args.patched,args.structured)
    print("STAGE5_OFFLINE_TESTS:", result["result"])
    print("TESTED:", "; ".join(result["tests"]))
