#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Prepare a compact, reproducible NYC ED ILI/pneumonia dataset for MONITUS.

Source (official NYC Open Data / DOHMH):
  Dataset: Emergency Department Visits and Admissions for Influenza-like Illness and/or Pneumonia
  API:     https://data.cityofnewyork.us/resource/2nwg-uqyg.json
  Meta:    https://data.cityofnewyork.us/api/views/2nwg-uqyg.json
  ID:      2nwg-uqyg

This script downloads a bounded subset (selected extract snapshot, period, and
residential ZCTA areas), validates it, deduplicates deterministically, and writes:
  - raw JSON (exact API rows as downloaded)
  - prepared CSV (compact, analysis-ready)
  - manifest JSON (provenance, query, counts, hashes)

No real patient data is used. mod_zcta identifies residential geographical
areas, not hospitals and not individuals.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Tuple
from urllib.parse import urlencode
from urllib.request import Request, urlopen

API_URL = "https://data.cityofnewyork.us/resource/2nwg-uqyg.json"
META_URL = "https://data.cityofnewyork.us/api/views/2nwg-uqyg.json"
DATASET_ID = "2nwg-uqyg"
DATASET_NAME = "Emergency Department Visits and Admissions for Influenza-like Illness and/or Pneumonia"
AGENCY = "NYC Department of Health and Mental Hygiene (DOHMH)"

# Deterministic selection (justified in docs/HISTORICAL_REPLAY_REPORT.md):
# - latest extraction snapshot to avoid cross-snapshot duplicate counting
# - winter 2021-2022 respiratory season window with complete per-area coverage
# - 8 high-volume residential ZCTAs manually chosen from a top-20 total_ed_visits
#   query across Bronx/Manhattan/Brooklyn/Queens (not random/representative)
SELECTED_EXTRACT_DATE = "2022-12-05T00:00:00.000"
DATE_START = "2021-11-01T00:00:00.000"
DATE_END = "2022-01-31T00:00:00.000"
SELECTED_ZCTAS = [
    "10029",  # Manhattan
    "10456",  # Bronx
    "10457",  # Bronx
    "10467",  # Bronx
    "11207",  # Brooklyn
    "11212",  # Brooklyn
    "11226",  # Brooklyn
    "11368",  # Queens
]
BOROUGH_BY_ZCTA = {
    "10029": "Manhattan",
    "10456": "Bronx",
    "10457": "Bronx",
    "10467": "Bronx",
    "11207": "Brooklyn",
    "11212": "Brooklyn",
    "11226": "Brooklyn",
    "11368": "Queens",
}
REQUIRED_FIELDS = ["extract_date", "date", "mod_zcta", "total_ed_visits", "ili_pne_visits", "ili_pne_admissions"]
INTEGER_FIELDS = ["total_ed_visits", "ili_pne_visits", "ili_pne_admissions"]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def build_query() -> Dict[str, str]:
    zcta_list = ",".join(f"'{z}'" for z in SELECTED_ZCTAS)
    where = (
        f"extract_date='{SELECTED_EXTRACT_DATE}' "
        f"AND date>='{DATE_START}' AND date<='{DATE_END}' "
        f"AND mod_zcta in({zcta_list})"
    )
    return {
        "$select": "extract_date,date,mod_zcta,total_ed_visits,ili_pne_visits,ili_pne_admissions",
        "$where": where,
        "$order": "date ASC, mod_zcta ASC",
        "$limit": "5000",
    }


def fetch_rows(timeout: int = 30) -> List[Dict]:
    params = build_query()
    url = API_URL + "?" + urlencode(params)
    req = Request(url, headers={"Accept": "application/json", "User-Agent": "MONITUS-historical-replay/1.0"})
    with urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if not isinstance(data, list):
        raise ValueError("API response is not a JSON list")
    return data


def parse_int_field(value: object, field: str, row_ctx: str) -> int:
    # Preserve genuine values: missing/suppressed/invalid are errors, never silently zeroed.
    if value is None:
        raise ValueError(f"Missing value for {field} at {row_ctx}")
    if isinstance(value, int):
        if value < 0:
            raise ValueError(f"Negative value for {field} at {row_ctx}: {value}")
        return value
    if isinstance(value, str):
        s = value.strip()
        if s == "" or s.lower() in {"null", "na", "n/a", "suppressed"}:
            raise ValueError(f"Missing/suppressed value for {field} at {row_ctx}: {value!r}")
        try:
            n = int(s)
        except ValueError as exc:
            raise ValueError(f"Invalid integer for {field} at {row_ctx}: {value!r}") from exc
        if n < 0:
            raise ValueError(f"Negative value for {field} at {row_ctx}: {n}")
        return n
    raise ValueError(f"Unsupported type for {field} at {row_ctx}: {type(value).__name__}")


def normalize_date(value: object, field: str, row_ctx: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Missing {field} at {row_ctx}")
    s = value.strip()
    # NYC API returns ISO timestamps like 2021-11-01T00:00:00.000
    for fmt in ("%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(s, fmt)
            return dt.strftime("%Y-%m-%d")
        except ValueError:
            continue
    raise ValueError(f"Invalid date for {field} at {row_ctx}: {value!r}")


def validate_and_normalize(rows: List[Dict]) -> Tuple[List[Dict], Dict]:
    stats = {
        "raw_rows": len(rows),
        "duplicate_rows_dropped": 0,
        "conflicting_duplicates": [],
        "invalid_rows": 0,
        "missing_rows": 0,
    }
    seen: Dict[Tuple[str, str, str], Dict] = {}
    normalized: List[Dict] = []

    for i, row in enumerate(rows):
        if not isinstance(row, dict):
            raise ValueError(f"Row {i} is not an object")
        for field in REQUIRED_FIELDS:
            if field not in row:
                raise ValueError(f"Row {i} missing required field {field}")
        ctx = f"row {i}"
        extract_date = normalize_date(row["extract_date"], "extract_date", ctx)
        obs_date = normalize_date(row["date"], "date", ctx)
        zcta = str(row["mod_zcta"]).strip()
        if not zcta:
            raise ValueError(f"Missing mod_zcta at {ctx}")
        ctx = f"date={obs_date} zcta={zcta} extract={extract_date}"

        total_ed = parse_int_field(row["total_ed_visits"], "total_ed_visits", ctx)
        ili_pne = parse_int_field(row["ili_pne_visits"], "ili_pne_visits", ctx)
        ili_adm = parse_int_field(row["ili_pne_admissions"], "ili_pne_admissions", ctx)

        if ili_pne > total_ed:
            raise ValueError(f"ili_pne_visits > total_ed_visits at {ctx}")
        if ili_adm > ili_pne:
            # Admissions should not exceed ILI/pne visits; flag as invalid.
            raise ValueError(f"ili_pne_admissions > ili_pne_visits at {ctx}")

        rec = {
            "extract_date": extract_date,
            "date": obs_date,
            "mod_zcta": zcta,
            "borough": BOROUGH_BY_ZCTA.get(zcta, "Unknown"),
            "total_ed_visits": total_ed,
            "ili_pne_visits": ili_pne,
            "ili_pne_admissions": ili_adm,
        }

        key = (extract_date, obs_date, zcta)
        if key in seen:
            stats["duplicate_rows_dropped"] += 1
            if seen[key] != rec:
                stats["conflicting_duplicates"].append({
                    "extract_date": extract_date, "date": obs_date, "mod_zcta": zcta,
                    "kept": seen[key], "dropped": rec,
                })
            continue
        seen[key] = rec
        normalized.append(rec)

    # Deterministic order
    normalized.sort(key=lambda r: (r["date"], r["mod_zcta"], r["extract_date"]))
    return normalized, stats


def compute_summary(rows: List[Dict]) -> Dict:
    dates = sorted({r["date"] for r in rows})
    zctas = sorted({r["mod_zcta"] for r in rows})
    by_zcta: Dict[str, int] = {}
    for r in rows:
        by_zcta[r["mod_zcta"]] = by_zcta.get(r["mod_zcta"], 0) + 1
    missing_cells = []
    for z in zctas:
        expected = len(dates)
        got = by_zcta.get(z, 0)
        if got != expected:
            missing_cells.append({"mod_zcta": z, "expected_days": expected, "observed_days": got, "missing_days": expected - got})
    return {
        "rows": len(rows),
        "distinct_dates": len(dates),
        "distinct_zctas": len(zctas),
        "date_min": dates[0] if dates else None,
        "date_max": dates[-1] if dates else None,
        "zctas": zctas,
        "rows_per_zcta": by_zcta,
        "missing_cells": missing_cells,
        "total_ed_visits_sum": sum(r["total_ed_visits"] for r in rows),
        "ili_pne_visits_sum": sum(r["ili_pne_visits"] for r in rows),
        "ili_pne_admissions_sum": sum(r["ili_pne_admissions"] for r in rows),
    }


def write_csv(rows: List[Dict], path: Path) -> None:
    fieldnames = ["extract_date", "date", "mod_zcta", "borough", "total_ed_visits", "ili_pne_visits", "ili_pne_admissions"]
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames, lineterminator="\n")
        w.writeheader()
        for r in rows:
            w.writerow({k: r[k] for k in fieldnames})


def main() -> int:
    parser = argparse.ArgumentParser(description="Prepare bounded NYC ED ILI/pneumonia dataset for MONITUS historical replay.")
    parser.add_argument("--download", action="store_true", help="Download from NYC Open Data API (network required).")
    parser.add_argument("--raw", default="data/real_world/nyc_ed_ili_pneumonia/nyc_ed_ili_raw.json", help="Raw JSON path.")
    parser.add_argument("--out", default="data/real_world/nyc_ed_ili_pneumonia/nyc_ed_ili_prepared.csv", help="Prepared CSV path.")
    parser.add_argument("--manifest", default="data/real_world/nyc_ed_ili_pneumonia/manifest.json", help="Manifest JSON path.")
    parser.add_argument("--timeout", type=int, default=30, help="HTTP timeout seconds.")
    args = parser.parse_args()

    raw_path = Path(args.raw)
    out_path = Path(args.out)
    manifest_path = Path(args.manifest)
    raw_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    if args.download:
        rows = fetch_rows(timeout=args.timeout)
        raw_path.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        source_mode = "downloaded_from_api"
    else:
        if not raw_path.exists():
            raise SystemExit(f"Raw file not found: {raw_path}. Use --download to fetch it.")
        rows = json.loads(raw_path.read_text(encoding="utf-8"))
        source_mode = "existing_raw_file"

    normalized, stats = validate_and_normalize(rows)
    if stats["conflicting_duplicates"]:
        raise SystemExit(f"Conflicting duplicates detected: {stats['conflicting_duplicates']}")
    write_csv(normalized, out_path)

    summary = compute_summary(normalized)
    manifest = {
        "dataset": {
            "id": DATASET_ID,
            "name": DATASET_NAME,
            "agency": AGENCY,
            "api_url": API_URL,
            "metadata_url": META_URL,
            "notes": "Residential mod_zcta areas, not hospitals and not individuals. Historical data; no real patient data.",
        },
        "selection": {
            "extract_date": SELECTED_EXTRACT_DATE,
            "date_start": DATE_START[:10],
            "date_end": DATE_END[:10],
            "selected_mod_zctas": SELECTED_ZCTAS,
            "borough_by_mod_zcta": BOROUGH_BY_ZCTA,
            "snapshot_policy": "Retrospective historical replay using fixed extraction snapshot 2022-12-05 (latest available when prepared); deduplicate by (extract_date,date,mod_zcta); reject conflicting duplicates.",
            "area_selection_method": "Actual F01 method: top-20 ZCTAs by sum(total_ed_visits) in the fixed snapshot and 2021-11-01..2022-01-31 window were queried; eight ZCTAs were manually chosen from that list for borough breadth (Bronx/Brooklyn/Manhattan/Queens) and complete 92/92 day coverage. Not random, not population-stratified.",
            "area_selection_limitations": "Selection bias and non-representativeness: high-volume urban ZCTAs are overrepresented; no Staten Island; no statistical weighting to NYC population or all 178 ZCTAs.",
            "terminology": {
                "analysis_type": "Retrospective historical replay on fixed 2022-12-05 extraction snapshot",
                "geographical_unit": "Residential geographical areas (mod_zcta), never hospitals",
                "indicator": "ILI/pneumonia visits per 100 emergency department visits (normalized visit proportion, not population incidence)",
                "signal_meaning": "Statistical signals requiring review, not confirmed outbreaks",
            },
            "as_of_note": "Observation-date baselines prevent future-observation leakage. Extraction-snapshot availability (2022-12-05) is separate and does not establish historically available real-time predictions.",
        },
        "query": build_query(),
        "source_mode": source_mode,
        "preparation": {
            "raw_rows": stats["raw_rows"],
            "prepared_rows": summary["rows"],
            "duplicate_rows_dropped": stats["duplicate_rows_dropped"],
            "conflicting_duplicates_count": len(stats["conflicting_duplicates"]),
            "invalid_rows": stats["invalid_rows"],
        },
        "summary": summary,
        "integrity": {
            "raw_sha256": sha256_file(raw_path),
            "prepared_csv_sha256": sha256_file(out_path),
        },
        "prepared_at_utc": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
    }
    # Self-referential hash is computed over the canonical manifest document
    # excluding the manifest_sha256 field itself, then written once.
    manifest_bytes = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    manifest["integrity"]["manifest_sha256"] = hashlib.sha256(manifest_bytes).hexdigest()
    manifest_path.write_bytes((json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))

    print(json.dumps({
        "raw": str(raw_path),
        "prepared": str(out_path),
        "manifest": str(manifest_path),
        "rows": summary["rows"],
        "dates": summary["distinct_dates"],
        "zctas": summary["distinct_zctas"],
        "duplicates_dropped": stats["duplicate_rows_dropped"],
        "conflicting_duplicates": len(stats["conflicting_duplicates"]),
        "prepared_sha256": manifest["integrity"]["prepared_csv_sha256"],
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
