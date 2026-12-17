# -*- coding: utf-8 -*-
"""Compute measured token differences from manually recorded model usage data."""
import argparse
import csv
from collections import defaultdict
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("csv_file", type=Path)
args = ap.parse_args()
rows = defaultdict(dict)
with args.csv_file.open(encoding="utf-8-sig", newline="") as f:
    for row in csv.DictReader(f):
        mode = (row.get("mode") or "").strip().lower()
        image = (row.get("image") or "").strip()
        raw_in = (row.get("input_tokens") or "").strip()
        raw_out = (row.get("output_tokens") or "").strip()
        if mode not in {"manual", "cloud"} or not image or not raw_in or not raw_out:
            continue
        rows[image][mode] = int(raw_in) + int(raw_out)

pairs = []
for image, samples in rows.items():
    if "cloud" not in samples or "manual" not in samples:
        continue
    saved = samples["manual"] - samples["cloud"]
    pct = (saved / samples["manual"] * 100) if samples["manual"] else 0
    pairs.append((image, samples["manual"], samples["cloud"], saved, pct))
for image, manual, cloud, saved, pct in pairs:
    print(f"{image}: manual={manual}, cloud={cloud}, difference={saved:+}, change={pct:+.1f}%")
if pairs:
    total = sum(p[1] for p in pairs)
    saved = sum(p[3] for p in pairs)
    print(f"TOTAL: {saved:+} tokens ({(saved / total * 100) if total else 0:+.1f}%)")
else:
    print("NO MATCHED MEASUREMENTS. Enter actual model input/output token counts for same prompt, photo, and model.")
