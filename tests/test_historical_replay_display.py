#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Regression tests for historical replay display terminology."""

import unittest

from ai_service.alert_verifier import AlertVerifier
from ai_service.regional_detector import RegionalDetector
from demo.historical_replay import _replay_explanation


class TestHistoricalReplayDisplayTerminology(unittest.TestCase):
    def test_replay_explanation_maps_shared_engine_hospital_wording(self):
        cases = [
            (
                "Single-site isolated anomaly at ZCTA_10456 on 2021-12-05. Not enough for regional corroboration. Must remain visible for local investigation. This is NOT a confirmed outbreak.",
                "Single-site isolated anomaly at ZCTA_10456 on 2021-12-05. Not enough for regional corroboration. Must remain visible for local investigation. This is NOT a confirmed outbreak.",
            ),
            (
                "Regional signal involving 2 hospitals on 2021-12-18, with persistence: 2 regional-signal days in trailing 3-day window. Requires review. NOT a confirmed outbreak.",
                "Regional signal involving 2 residential areas on 2021-12-18, with persistence: 2 regional-signal days in trailing 3-day window. Requires review. NOT a confirmed outbreak.",
            ),
            (
                "Regional signal involving 1 hospital on 2021-12-17 (same day), but persistence check not met.",
                "Regional signal involving 1 residential area on 2021-12-17 (same day), but persistence check not met.",
            ),
            (
                "Individual-hospital anomaly only: 1 hospital (ZCTA_11226) shows positive anomaly on 2021-12-17. Not enough for regional corroboration.",
                "Individual-area anomaly only: 1 residential area (ZCTA_11226) shows positive anomaly on 2021-12-17. Not enough for regional corroboration.",
            ),
        ]
        for source, expected in cases:
            with self.subTest(source=source):
                self.assertEqual(_replay_explanation(source), expected)

    def test_formatter_only_targets_engine_explanation_wording(self):
        # Existing replay disclaimers are hardcoded in the UI and are not routed
        # through _replay_explanation(); this confirms the function only rewrites
        # the specific hospital wording produced by shared engines.
        text = "No anomalies detected."
        self.assertEqual(_replay_explanation(text), text)

    def test_synthetic_engine_explanations_remain_unchanged(self):
        regional_reports = [
            {
                "date": "2024-03-18",
                "supporting_hospitals": ["HOSP_SOU", "HOSP_TUN"],
                "supporting_hospital_details": {
                    "HOSP_SOU": {"anomaly_score": 12.82},
                    "HOSP_TUN": {"anomaly_score": 3.65},
                },
                "num_supporting_sites": 2,
                "regional_signal": True,
                "explanatory_reason": "Possible regional outbreak signal",
            },
            {
                "date": "2024-03-17",
                "supporting_hospitals": ["HOSP_SOU", "HOSP_TUN"],
                "supporting_hospital_details": {
                    "HOSP_SOU": {"anomaly_score": 5.39},
                    "HOSP_TUN": {"anomaly_score": 5.46},
                },
                "num_supporting_sites": 2,
                "regional_signal": True,
                "explanatory_reason": "Possible regional outbreak signal",
            },
        ]
        individual = {
            "HOSP_SOU": [{"date": "2024-03-17"}, {"date": "2024-03-18"}],
            "HOSP_TUN": [{"date": "2024-03-17"}, {"date": "2024-03-18"}],
        }
        assessments = AlertVerifier(persistence_days=2, persistence_window=3).verify(regional_reports, individual)
        explanation = assessments[1]["explanation"]
        self.assertIn("hospitals", explanation)
        self.assertNotIn("residential areas", explanation)

        detector = RegionalDetector(min_supporting_hospitals=2)
        result = detector.corroborate({
            "HOSP_A": [{"date": "2024-03-01", "anomaly_flag": True, "anomaly_score": 4.0, "observed_cases": 10, "city": "A"}],
            "HOSP_B": [{"date": "2024-03-01", "anomaly_flag": True, "anomaly_score": 4.2, "observed_cases": 11, "city": "B"}],
        })
        self.assertIn("hospitals", result[0]["explanatory_reason"])
        self.assertNotIn("residential areas", result[0]["explanatory_reason"])


if __name__ == "__main__":
    unittest.main()
