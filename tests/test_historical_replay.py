#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Focused tests for NYC historical replay (offline, deterministic)."""

from __future__ import annotations

import csv
import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ai_service.historical_replay import (
    DEFAULT_DATASET_PATH,
    DEFAULT_MANIFEST_PATH,
    ReplayConfig,
    load_and_run,
    load_manifest,
    load_prepared_rows,
    prepare_area_observations,
    run_replay,
    summarize_replay,
)
# Import preparation helpers by file path (scripts/ is not a package).
import importlib.util as _importlib_util
from pathlib import Path as _Path
_prep_path = _Path(__file__).resolve().parents[1] / "scripts" / "prepare_nyc_ed_ili.py"
_spec = _importlib_util.spec_from_file_location("prepare_nyc_ed_ili", _prep_path)
_prep = _importlib_util.module_from_spec(_spec)
assert _spec and _spec.loader
_spec.loader.exec_module(_prep)
build_query = _prep.build_query
compute_summary = _prep.compute_summary
normalize_date = _prep.normalize_date
parse_int_field = _prep.parse_int_field
sha256_file = _prep.sha256_file
validate_and_normalize = _prep.validate_and_normalize
write_csv = _prep.write_csv


class TestPrepareNYCEDILI(unittest.TestCase):
    def _sample_rows(self):
        return [
            {
                "extract_date": "2022-12-05T00:00:00.000",
                "date": "2021-11-01T00:00:00.000",
                "mod_zcta": "10029",
                "total_ed_visits": "180",
                "ili_pne_visits": "13",
                "ili_pne_admissions": "4",
            },
            {
                "extract_date": "2022-12-05T00:00:00.000",
                "date": "2021-11-02T00:00:00.000",
                "mod_zcta": "10029",
                "total_ed_visits": "190",
                "ili_pne_visits": "20",
                "ili_pne_admissions": "5",
            },
        ]

    def test_parse_and_normalize_api_fields(self):
        self.assertEqual(normalize_date("2021-11-01T00:00:00.000", "date", "ctx"), "2021-11-01")
        self.assertEqual(parse_int_field("13", "ili_pne_visits", "ctx"), 13)
        self.assertEqual(parse_int_field(0, "ili_pne_visits", "ctx"), 0)

    def test_missing_or_invalid_values_raise(self):
        with self.assertRaises(ValueError):
            parse_int_field("", "total_ed_visits", "ctx")
        with self.assertRaises(ValueError):
            parse_int_field("suppressed", "total_ed_visits", "ctx")
        with self.assertRaises(ValueError):
            parse_int_field(-1, "total_ed_visits", "ctx")
        with self.assertRaises(ValueError):
            parse_int_field("abc", "total_ed_visits", "ctx")

    def test_snapshot_deduplication_drops_identical_duplicate(self):
        rows = self._sample_rows() + [self._sample_rows()[0].copy()]
        normalized, stats = validate_and_normalize(rows)
        self.assertEqual(stats["raw_rows"], 3)
        self.assertEqual(stats["duplicate_rows_dropped"], 1)
        self.assertEqual(len(stats["conflicting_duplicates"]), 0)
        self.assertEqual(len(normalized), 2)

    def test_conflicting_duplicate_is_reported(self):
        rows = self._sample_rows()
        conflict = rows[0].copy()
        conflict["ili_pne_visits"] = "99"  # conflicting revision
        rows.append(conflict)
        normalized, stats = validate_and_normalize(rows)
        self.assertEqual(stats["duplicate_rows_dropped"], 1)
        self.assertEqual(len(stats["conflicting_duplicates"]), 1)
        # kept first occurrence
        kept = [r for r in normalized if r["date"] == "2021-11-01"][0]
        self.assertEqual(kept["ili_pne_visits"], 13)

    def test_invalid_logical_rows_raise(self):
        rows = self._sample_rows()
        rows[0]["ili_pne_visits"] = "999"  # exceeds total
        with self.assertRaises(ValueError):
            validate_and_normalize(rows)

    def test_deterministic_preparation_and_hashes(self):
        rows = list(reversed(self._sample_rows()))  # out of order
        n1, _ = validate_and_normalize(rows)
        n2, _ = validate_and_normalize(rows)
        self.assertEqual(n1, n2)
        with tempfile.TemporaryDirectory() as td:
            p1 = Path(td) / "a.csv"
            p2 = Path(td) / "b.csv"
            write_csv(n1, p1)
            write_csv(n2, p2)
            self.assertEqual(sha256_file(p1), sha256_file(p2))
            # stable content
            self.assertEqual(p1.read_bytes(), p2.read_bytes())

    def test_manifest_query_is_bounded_and_snapshot_scoped(self):
        q = build_query()
        self.assertIn("extract_date='2022-12-05T00:00:00.000'", q["$where"])
        self.assertIn("mod_zcta in(", q["$where"])
        self.assertEqual(q["$limit"], "5000")
        self.assertIn("date", q["$order"])
        self.assertIn("mod_zcta", q["$order"])

    def test_summary_reports_missing_cells(self):
        rows = [
            {"extract_date": "2022-12-05", "date": "2021-11-01", "mod_zcta": "10029", "borough": "Manhattan", "total_ed_visits": 1, "ili_pne_visits": 0, "ili_pne_admissions": 0},
            {"extract_date": "2022-12-05", "date": "2021-11-02", "mod_zcta": "10029", "borough": "Manhattan", "total_ed_visits": 1, "ili_pne_visits": 0, "ili_pne_admissions": 0},
            {"extract_date": "2022-12-05", "date": "2021-11-01", "mod_zcta": "10456", "borough": "Bronx", "total_ed_visits": 1, "ili_pne_visits": 0, "ili_pne_admissions": 0},
        ]
        s = compute_summary(rows)
        self.assertEqual(s["rows"], 3)
        self.assertEqual(s["distinct_dates"], 2)
        self.assertEqual(s["distinct_zctas"], 2)
        self.assertEqual(len(s["missing_cells"]), 1)
        self.assertEqual(s["missing_cells"][0]["mod_zcta"], "10456")
        self.assertEqual(s["missing_cells"][0]["missing_days"], 1)


class TestHistoricalReplay(unittest.TestCase):
    def test_real_prepared_dataset_loads_and_has_provenance(self):
        self.assertTrue(DEFAULT_DATASET_PATH.exists())
        self.assertTrue(DEFAULT_MANIFEST_PATH.exists())
        manifest = load_manifest(DEFAULT_MANIFEST_PATH)
        rows = load_prepared_rows(DEFAULT_DATASET_PATH)
        self.assertEqual(manifest["dataset"]["id"], "2nwg-uqyg")
        self.assertEqual(manifest["selection"]["extract_date"], "2022-12-05T00:00:00.000")
        self.assertEqual(len(rows), manifest["summary"]["rows"])
        self.assertEqual(manifest["summary"]["distinct_zctas"], 8)
        self.assertEqual(manifest["summary"]["distinct_dates"], 92)
        # Integrity hash matches actual file
        actual = sha256_file(DEFAULT_DATASET_PATH)
        self.assertEqual(manifest["integrity"]["prepared_csv_sha256"], actual)

    def test_prepare_area_observations_preserves_identity_and_rate(self):
        rows = load_prepared_rows(DEFAULT_DATASET_PATH)
        obs_by_area, issues = prepare_area_observations(rows, rate_scale=100.0)
        self.assertEqual(len(obs_by_area), 8)
        self.assertEqual(issues, [])
        # Residential ZCTA identity preserved (no hospital naming)
        for area_id, obs in obs_by_area.items():
            self.assertTrue(area_id.startswith("ZCTA_"))
            for o in obs:
                self.assertEqual(o["area_id"], area_id)
                self.assertIn("ZCTA", o["city"])
                self.assertNotIn("HOSP_", o["hospital_id"])
                self.assertIn("borough", o)
                # genuine raw counts preserved
                self.assertIn("ili_pne_visits", o)
                self.assertIn("total_ed_visits", o)
                # rate is percent of total ED visits
                expected = (o["ili_pne_visits"] / o["total_ed_visits"]) * 100.0
                self.assertAlmostEqual(o["ili_pne_rate_percent"], round(expected, 4), places=3)

    def test_invalid_denominator_is_excluded_without_imputation(self):
        rows = [
            {"extract_date": "2022-12-05", "date": "2021-11-01", "mod_zcta": "10029", "borough": "Manhattan", "total_ed_visits": "0", "ili_pne_visits": "0", "ili_pne_admissions": "0"},
            {"extract_date": "2022-12-05", "date": "2021-11-02", "mod_zcta": "10029", "borough": "Manhattan", "total_ed_visits": "100", "ili_pne_visits": "10", "ili_pne_admissions": "1"},
        ]
        obs_by_area, issues = prepare_area_observations(rows)
        self.assertEqual(len(obs_by_area["ZCTA_10029"]), 1)  # zero-denominator excluded
        self.assertEqual(issues[0]["issue"], "invalid_denominator")

    def test_duplicate_observation_is_not_double_counted(self):
        rows = [
            {"extract_date": "2022-12-05", "date": "2021-11-01", "mod_zcta": "10029", "borough": "Manhattan", "total_ed_visits": "100", "ili_pne_visits": "10", "ili_pne_admissions": "1"},
            {"extract_date": "2022-12-05", "date": "2021-11-01", "mod_zcta": "10029", "borough": "Manhattan", "total_ed_visits": "100", "ili_pne_visits": "10", "ili_pne_admissions": "1"},
        ]
        obs_by_area, issues = prepare_area_observations(rows)
        self.assertEqual(len(obs_by_area["ZCTA_10029"]), 1)
        self.assertTrue(any(i["issue"] == "duplicate_observation" for i in issues))

    def test_temporal_leakage_prevention(self):
        # Build synthetic-like area series where a huge spike appears late.
        # If future data leaked into baseline, early days would be affected.
        rows = []
        for i in range(40):
            day = f"2021-11-{i+1:02d}" if i < 30 else f"2021-12-{i-29:02d}"
            # stable baseline then massive spike at the end
            ili = 10 if i < 35 else 90
            rows.append({"extract_date": "2022-12-05", "date": day, "mod_zcta": "10029", "borough": "Manhattan", "total_ed_visits": "100", "ili_pne_visits": str(ili), "ili_pne_admissions": "1"})
        obs_by_area, _ = prepare_area_observations(rows)
        replay = run_replay(obs_by_area, config=ReplayConfig(window_size=21, threshold=3.5))
        results = replay["individual_results"]["ZCTA_10029"]
        # First analyzed day is index 21 (22nd day). Its baseline uses only previous 21 days.
        first = results[0]
        self.assertEqual(first["date"], rows[21]["date"])
        # Baseline median should reflect the stable 10% rate, not the future 90% spike.
        self.assertLess(first["baseline_median"], 20.0)
        self.assertFalse(first["anomaly_flag"])

    def test_replay_is_deterministic(self):
        r1 = load_and_run(DEFAULT_DATASET_PATH, DEFAULT_MANIFEST_PATH, ReplayConfig())
        r2 = load_and_run(DEFAULT_DATASET_PATH, DEFAULT_MANIFEST_PATH, ReplayConfig())
        s1 = r1["summary"]
        s2 = r2["summary"]
        self.assertEqual(s1["total_observations_loaded"], s2["total_observations_loaded"])
        self.assertEqual(s1["total_area_days_analyzed"], s2["total_area_days_analyzed"])
        self.assertEqual(s1["anomaly_area_day_count"], s2["anomaly_area_day_count"])
        self.assertEqual(s1["regional_signal_day_count"], s2["regional_signal_day_count"])
        self.assertEqual(s1["review_required_day_count"], s2["review_required_day_count"])
        self.assertEqual(s1["representative_signals"], s2["representative_signals"])
        # Deep check: same statuses per date
        a1 = [(a["date"], a["status"], a["num_supporting_sites"]) for a in r1["replay"]["assessments"]]
        a2 = [(a["date"], a["status"], a["num_supporting_sites"]) for a in r2["replay"]["assessments"]]
        self.assertEqual(a1, a2)

    def test_replay_outputs_actual_results(self):
        result = load_and_run()
        s = result["summary"]
        self.assertEqual(s["areas_analyzed"], 8)
        self.assertEqual(s["total_observations_loaded"], 736)
        self.assertEqual(s["total_area_days_analyzed"], 568)  # 8 * (92-21)
        self.assertGreaterEqual(s["anomaly_area_day_count"], 0)
        # The selected winter period should produce some signals; assert structure.
        for sig in s["representative_signals"]:
            self.assertIn("date", sig)
            self.assertIn("status", sig)
            self.assertIn("explanation", sig)
            self.assertIsInstance(sig["area_details"], list)

    def test_isolation_from_synthetic_scenarios(self):
        # Replay uses its own dataset path and does not read synthetic scenario files.
        result = load_and_run()
        manifest = result["manifest"]
        self.assertEqual(manifest["dataset"]["id"], "2nwg-uqyg")
        self.assertTrue(manifest["integrity"]["prepared_csv_sha256"])
        # No synthetic hospital IDs appear
        for area_id in result["replay"]["individual_results"].keys():
            self.assertNotIn("HOSP_", area_id)
            self.assertTrue(area_id.startswith("ZCTA_"))

    def test_render_component_offline_with_mocked_streamlit(self):
        # The component must be importable and runnable offline without credentials.
        import demo.historical_replay as hr

        # Mock streamlit widgets to capture calls; no network, no credentials.
        class _Ctx:
            def __enter__(self): return self
            def __exit__(self, *a): return False
        class _Col(_Ctx):
            def metric(self, *a, **k): return None
        def cols(spec):
            n = len(spec) if isinstance(spec, (list, tuple)) else int(spec)
            return [_Col() for _ in range(n)]
        with mock.patch.object(hr.st, "subheader"), \
             mock.patch.object(hr.st, "caption"), \
             mock.patch.object(hr.st, "markdown"), \
             mock.patch.object(hr.st, "info"), \
             mock.patch.object(hr.st, "warning"), \
             mock.patch.object(hr.st, "success"), \
             mock.patch.object(hr.st, "error"), \
             mock.patch.object(hr.st, "write"), \
             mock.patch.object(hr.st, "dataframe"), \
             mock.patch.object(hr.st, "plotly_chart"), \
             mock.patch.object(hr.st, "expander", return_value=_Ctx()), \
             mock.patch.object(hr.st, "columns", side_effect=cols), \
             mock.patch.object(hr.st, "selectbox", side_effect=lambda label, options, **k: options[k.get("index", 0)] if options else None):
            # Should run fully offline using the prepared local dataset.
            hr.render_historical_replay()

    def test_existing_synthetic_pipeline_unaffected_smoke(self):
        # Guard: existing synthetic detector still works on synthetic data.
        from ai_service.anomaly_detector import AnomalyDetector
        det = AnomalyDetector(window_size=21, threshold=3.5)
        csv_path = Path(__file__).resolve().parents[1] / "data" / "synthetic" / "normal.csv"
        if csv_path.exists():
            res = det.analyze_file(csv_path)
            self.assertIsInstance(res, dict)
            self.assertGreater(len(res), 0)


if __name__ == "__main__":
    unittest.main()
