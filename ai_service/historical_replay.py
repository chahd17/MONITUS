#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Historical replay of MONITUS detection on real NYC ED ILI/pneumonia data.

This module is independent from the synthetic scenario pipeline.
It adapts real residential-area observations (mod_zcta) to the existing
statistical detector/regional corroboration/verifier without modifying them.

Important: mod_zcta identifies residential geographical areas, not hospitals
and not individuals. Results are surveillance signals, not confirmed outbreaks.
"""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from ai_service.alert_verifier import AlertVerifier
from ai_service.anomaly_detector import AnomalyDetector
from ai_service.regional_detector import RegionalDetector

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATASET_PATH = PROJECT_ROOT / "data" / "real_world" / "nyc_ed_ili_pneumonia" / "nyc_ed_ili_prepared.csv"
DEFAULT_MANIFEST_PATH = PROJECT_ROOT / "data" / "real_world" / "nyc_ed_ili_pneumonia" / "manifest.json"

# Detector parameters (kept explicit; same engine, justified for rate-based replay)
DEFAULT_WINDOW_SIZE = 21
DEFAULT_THRESHOLD = 3.5
DEFAULT_MIN_SUPPORTING_AREAS = 2
DEFAULT_PERSISTENCE_DAYS = 2
DEFAULT_PERSISTENCE_WINDOW = 3


@dataclass(frozen=True)
class ReplayConfig:
    window_size: int = DEFAULT_WINDOW_SIZE
    threshold: float = DEFAULT_THRESHOLD
    min_supporting_areas: int = DEFAULT_MIN_SUPPORTING_AREAS
    persistence_days: int = DEFAULT_PERSISTENCE_DAYS
    persistence_window: int = DEFAULT_PERSISTENCE_WINDOW
    # Rate per 100 ED visits. This normalizes for varying ED volume across
    # areas/days (denominator = total_ed_visits). Raw counts are preserved.
    rate_scale: float = 100.0


def load_manifest(path: Path = DEFAULT_MANIFEST_PATH) -> Dict:
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def load_prepared_rows(path: Path = DEFAULT_DATASET_PATH) -> List[Dict]:
    with path.open("r", encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def _parse_int(value: object, field: str, ctx: str) -> int:
    if value is None:
        raise ValueError(f"Missing {field} at {ctx}")
    s = str(value).strip()
    if s == "" or s.lower() in {"null", "na", "n/a", "suppressed"}:
        raise ValueError(f"Missing/suppressed {field} at {ctx}")
    n = int(s)
    if n < 0:
        raise ValueError(f"Negative {field} at {ctx}")
    return n


def _parse_date(value: object, ctx: str) -> str:
    s = str(value).strip()
    # Accept YYYY-MM-DD
    date.fromisoformat(s)
    return s


def prepare_area_observations(rows: List[Dict], rate_scale: float = 100.0) -> Tuple[Dict[str, List[Dict]], List[Dict]]:
    """Convert prepared CSV rows to detector-ready observations.

    Returns (observations_by_area_id, data_quality_issues).
    Observations are sorted by date. No missing/suppressed values are imputed.
    """
    issues: List[Dict] = []
    by_area: Dict[str, List[Dict]] = {}

    for i, row in enumerate(rows):
        ctx = f"row {i}"
        obs_date = _parse_date(row.get("date"), ctx)
        zcta = str(row.get("mod_zcta", "")).strip()
        if not zcta:
            raise ValueError(f"Missing mod_zcta at {ctx}")
        borough = str(row.get("borough", "Unknown")).strip() or "Unknown"
        ctx = f"date={obs_date} zcta={zcta}"

        total_ed = _parse_int(row.get("total_ed_visits"), "total_ed_visits", ctx)
        ili_pne = _parse_int(row.get("ili_pne_visits"), "ili_pne_visits", ctx)
        ili_adm = _parse_int(row.get("ili_pne_admissions"), "ili_pne_admissions", ctx)

        if ili_pne > total_ed:
            raise ValueError(f"ili_pne_visits exceeds total_ed_visits at {ctx}")
        if ili_adm > ili_pne:
            raise ValueError(f"ili_pne_admissions exceeds ili_pne_visits at {ctx}")
        if total_ed <= 0:
            # Cannot compute a valid rate; keep the row out of detection but record it.
            issues.append({
                "date": obs_date,
                "mod_zcta": zcta,
                "issue": "invalid_denominator",
                "detail": f"total_ed_visits={total_ed}; observation excluded from rate-based detection (no imputation).",
            })
            continue

        rate = (ili_pne / total_ed) * float(rate_scale)
        area_id = f"ZCTA_{zcta}"
        obs = {
            "date": obs_date,
            "hospital_id": area_id,  # detector field name; represents a residential ZCTA area
            "area_id": area_id,
            "mod_zcta": zcta,
            "city": f"{borough} (ZCTA {zcta})",
            "borough": borough,
            # Detector uses this numeric field for median/MAD scoring.
            "respiratory_cases": rate,
            # Preserved genuine source values for display/audit.
            "total_ed_visits": total_ed,
            "ili_pne_visits": ili_pne,
            "ili_pne_admissions": ili_adm,
            "ili_pne_rate_percent": round(rate, 4),
            "extract_date": str(row.get("extract_date", "")).strip(),
        }
        by_area.setdefault(area_id, []).append(obs)

    # Sort and reject duplicate date/area observations.
    for area_id, obs_list in by_area.items():
        obs_list.sort(key=lambda r: r["date"])
        seen_dates = set()
        deduped = []
        for obs in obs_list:
            d = obs["date"]
            if d in seen_dates:
                issues.append({
                    "date": d,
                    "mod_zcta": obs["mod_zcta"],
                    "issue": "duplicate_observation",
                    "detail": "Duplicate date/area observation encountered; kept first, dropped later (no double counting).",
                })
                continue
            seen_dates.add(d)
            deduped.append(obs)
        by_area[area_id] = deduped

    return by_area, issues


def run_replay(
    observations_by_area: Dict[str, List[Dict]],
    config: ReplayConfig = ReplayConfig(),
) -> Dict:
    """Run statistical detection + regional corroboration + verification.

    Uses existing MONITUS engines. No future leakage: the detector only uses the
    previous window_size observations.
    """
    detector = AnomalyDetector(window_size=config.window_size, threshold=config.threshold)
    regional = RegionalDetector(min_supporting_hospitals=config.min_supporting_areas)
    verifier = AlertVerifier(
        persistence_days=config.persistence_days,
        persistence_window=config.persistence_window,
    )

    individual_results: Dict[str, List[Dict]] = {}
    for area_id in sorted(observations_by_area.keys()):
        obs = observations_by_area[area_id]
        results = detector.detect_anomalies_for_hospital(obs)
        # Enrich results with real-world fields while keeping detector-computed scores.
        by_date = {o["date"]: o for o in obs}
        enriched = []
        for r in results:
            src = by_date.get(r["date"], {})
            enriched.append({
                **r,
                # Keep detector's computed anomaly fields; fix observed_cases to be the real rate.
                "observed_rate_percent": src.get("ili_pne_rate_percent", r["observed_cases"]),
                "observed_cases_raw_ili_pne": src.get("ili_pne_visits"),
                "total_ed_visits": src.get("total_ed_visits"),
                "ili_pne_admissions": src.get("ili_pne_admissions"),
                "mod_zcta": src.get("mod_zcta"),
                "borough": src.get("borough"),
                "area_label": src.get("city", r.get("city", area_id)),
                "metric_name": "ili_pne_visits_per_100_ed_visits",
            })
        individual_results[area_id] = enriched

    regional_reports = regional.corroborate(individual_results)
    assessments = verifier.verify(regional_reports, individual_results)

    return {
        "config": {
            "window_size": config.window_size,
            "threshold": config.threshold,
            "min_supporting_areas": config.min_supporting_areas,
            "persistence_days": config.persistence_days,
            "persistence_window": config.persistence_window,
            "rate_scale": config.rate_scale,
            "metric": "ILI/pneumonia ED visits per 100 total ED visits (rate percent)",
        },
        "individual_results": individual_results,
        "regional_reports": regional_reports,
        "assessments": assessments,
    }


def summarize_replay(replay: Dict, observations_by_area: Dict[str, List[Dict]], issues: List[Dict]) -> Dict:
    individual = replay["individual_results"]
    reports = replay["regional_reports"]
    assessments = replay["assessments"]

    total_obs = sum(len(v) for v in observations_by_area.values())
    total_analyzed = sum(len(v) for v in individual.values())
    anomaly_rows = [r for rows in individual.values() for r in rows if r.get("anomaly_flag")]
    regional_signal_reports = [r for r in reports if r.get("regional_signal")]
    review_assessments = [a for a in assessments if a.get("status") == "REGIONAL_SIGNAL_REQUIRES_REVIEW"]
    unconfirmed_assessments = [a for a in assessments if a.get("status") == "REGIONAL_SIGNAL_UNCONFIRMED"]
    isolated_assessments = [a for a in assessments if a.get("status") == "ISOLATED_ANOMALY"]

    # Per-area anomaly counts
    per_area = {}
    for area_id, rows in individual.items():
        flags = [r for r in rows if r.get("anomaly_flag")]
        per_area[area_id] = {
            "area_label": rows[0]["area_label"] if rows else area_id,
            "observations_analyzed": len(rows),
            "anomaly_days": len(flags),
            "max_score": max((r["anomaly_score"] for r in rows), default=None),
        }

    # Representative signals: review-required first, then unconfirmed, then isolated.
    def _pack_assessment(a: Dict) -> Dict:
        date_str = a["date"]
        # collect area details for that date
        details = []
        for area_id in a.get("supporting_hospitals", []):
            row = next((r for r in individual.get(area_id, []) if r["date"] == date_str), None)
            if row:
                details.append({
                    "area_id": area_id,
                    "area_label": row.get("area_label", area_id),
                    "mod_zcta": row.get("mod_zcta"),
                    "observed_rate_percent": row.get("observed_rate_percent"),
                    "baseline_median": row.get("baseline_median"),
                    "mad": row.get("mad"),
                    "anomaly_score": row.get("anomaly_score"),
                    "ili_pne_visits": row.get("observed_cases_raw_ili_pne"),
                    "total_ed_visits": row.get("total_ed_visits"),
                })
        return {
            "date": date_str,
            "status": a.get("status"),
            "num_supporting_areas": a.get("num_supporting_sites"),
            "supporting_areas": a.get("supporting_hospitals", []),
            "explanation": a.get("explanation"),
            "evidence_dates": a.get("evidence_dates", []),
            "checks_passed": a.get("checks_passed", []),
            "checks_failed": a.get("checks_failed", []),
            "area_details": details,
        }

    representative = []
    for bucket in (review_assessments, unconfirmed_assessments, isolated_assessments):
        for a in bucket:
            representative.append(_pack_assessment(a))
            if len(representative) >= 6:
                break
        if len(representative) >= 6:
            break

    return {
        "total_observations_loaded": total_obs,
        "total_area_days_analyzed": total_analyzed,
        "areas_analyzed": len(individual),
        "area_ids": sorted(individual.keys()),
        "anomaly_area_day_count": len(anomaly_rows),
        "regional_signal_day_count": len(regional_signal_reports),
        "review_required_day_count": len(review_assessments),
        "unconfirmed_regional_day_count": len(unconfirmed_assessments),
        "isolated_anomaly_day_count": len(isolated_assessments),
        "per_area": per_area,
        "representative_signals": representative,
        "data_quality_issues": issues,
        "data_quality_issue_count": len(issues),
    }


def load_and_run(
    dataset_path: Path = DEFAULT_DATASET_PATH,
    manifest_path: Path = DEFAULT_MANIFEST_PATH,
    config: ReplayConfig = ReplayConfig(),
) -> Dict:
    """Load prepared data + manifest and run the historical replay."""
    rows = load_prepared_rows(dataset_path)
    manifest = load_manifest(manifest_path) if manifest_path.exists() else None
    observations_by_area, issues = prepare_area_observations(rows, rate_scale=config.rate_scale)
    replay = run_replay(observations_by_area, config=config)
    summary = summarize_replay(replay, observations_by_area, issues)
    return {
        "manifest": manifest,
        "rows": rows,
        "observations_by_area": observations_by_area,
        "issues": issues,
        "replay": replay,
        "summary": summary,
    }
