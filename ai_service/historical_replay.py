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
            "hospital_id": area_id,  # engine field name only; represents a residential ZCTA area, not a hospital
            "area_id": area_id,
            "mod_zcta": zcta,
            "city": f"{borough} (ZCTA {zcta})",
            "borough": borough,
            # Detector uses this numeric field for median/MAD scoring.
            # Full floating-point rate is passed to the detector; no integer rounding or truncation.
            "respiratory_cases": rate,
            # Preserved genuine source values for display/audit.
            "total_ed_visits": total_ed,
            "ili_pne_visits": ili_pne,
            "ili_pne_admissions": ili_adm,
            "ili_pne_rate_percent": rate,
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
        # Note: the unchanged engine casts `respiratory_cases` to int for its
        # `observed_cases` display field. The exact floating-point rate is
        # exposed separately as `observed_rate_percent` with no truncation.
        by_date = {o["date"]: o for o in obs}
        enriched = []
        for r in results:
            src = by_date.get(r["date"], {})
            enriched.append({
                **r,
                "observed_rate_percent": src.get("ili_pne_rate_percent", float(r.get("observed_cases", 0))),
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
        "methodology": {
            "analysis_type": "Retrospective historical replay on fixed extraction snapshot 2022-12-05",
            "geographical_unit": "Residential geographical areas (mod_zcta), never hospitals",
            "indicator": "ILI/pneumonia visits per 100 emergency department visits (normalized visit proportion, not population incidence)",
            "signal_meaning": "Statistical signals requiring review, not confirmed outbreaks",
            "leakage_scope": "Observation-date baseline uses previous window only (no future observation leakage); extraction-snapshot availability is not real-time historical availability",
        },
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


def check_calendar_consecutiveness(observations_by_area: Dict[str, List[Dict]]) -> Dict:
    """Report consecutive calendar-day integrity for each area.

    The unchanged detector uses a fixed number of previous *observations* (not
    calendar days). This helper makes date gaps explicit so that persistence
    and baseline-window interpretations remain scientifically honest.
    """
    gaps = []
    for area_id, obs in sorted(observations_by_area.items()):
        dates = [r["date"] for r in obs]
        for prev, curr in zip(dates, dates[1:]):
            d_prev = date.fromisoformat(prev)
            d_curr = date.fromisoformat(curr)
            delta = (d_curr - d_prev).days
            if delta != 1:
                gaps.append({
                    "area_id": area_id,
                    "mod_zcta": obs[0].get("mod_zcta"),
                    "from_date": prev,
                    "to_date": curr,
                    "missing_calendar_days": delta - 1,
                })
    return {"consecutive": len(gaps) == 0, "gap_count": len(gaps), "gaps": gaps}


def run_sensitivity_analysis(
    dataset_path: Path = DEFAULT_DATASET_PATH,
    manifest_path: Path = DEFAULT_MANIFEST_PATH,
    windows: Tuple[int, ...] = (14, 21, 28),
    thresholds: Tuple[float, ...] = (3.0, 3.5, 4.0),
) -> Dict:
    """Offline bounded sensitivity analysis across baseline windows/thresholds.

    Corroboration (>=2 areas) and persistence (2 of 3 days) stay unchanged.
    A common eligible evaluation period is used for fair comparisons:
    the date range after the largest baseline window (28 days) across all areas.
    """
    rows = load_prepared_rows(dataset_path)
    observations_by_area, issues = prepare_area_observations(rows)
    if issues:
        raise ValueError(f"Prepared dataset contains data quality issues: {issues}")
    calendar = check_calendar_consecutiveness(observations_by_area)
    if not calendar["consecutive"]:
        raise ValueError(f"Expected consecutive calendar days for sensitivity analysis: {calendar}")

    all_dates = sorted({o["date"] for obs in observations_by_area.values() for o in obs})
    max_window = max(windows)
    common_start = all_dates[max_window]
    common_end = all_dates[-1]
    representative_dates = ("2021-12-18", "2021-12-19", "2021-12-20")

    configs = []
    for window in windows:
        for threshold in thresholds:
            cfg = ReplayConfig(window_size=window, threshold=threshold)
            replay = run_replay(observations_by_area, config=cfg)
            individual = replay["individual_results"]
            assessments = replay["assessments"]
            # Common eligible evaluation period for all configurations
            eligible_rows = [
                r for area_rows in individual.values() for r in area_rows
                if common_start <= r["date"] <= common_end
            ]
            eligible_assessments = [
                a for a in assessments if common_start <= a["date"] <= common_end
            ]
            anomaly_rows = [r for r in eligible_rows if r.get("anomaly_flag")]
            regional_days = [
                a for a in eligible_assessments
                if a.get("status") in {"REGIONAL_SIGNAL_REQUIRES_REVIEW", "REGIONAL_SIGNAL_UNCONFIRMED"}
            ]
            review_days = [
                a for a in eligible_assessments if a.get("status") == "REGIONAL_SIGNAL_REQUIRES_REVIEW"
            ]
            rep_details = {}
            for d in representative_dates:
                a = next((x for x in eligible_assessments if x["date"] == d), None)
                rep_details[d] = {
                    "status": a.get("status") if a else None,
                    "supporting_areas": a.get("num_supporting_sites", 0) if a else 0,
                    "review_required": bool(a and a.get("status") == "REGIONAL_SIGNAL_REQUIRES_REVIEW"),
                    "regional_signal": bool(a and a.get("status") in {"REGIONAL_SIGNAL_REQUIRES_REVIEW", "REGIONAL_SIGNAL_UNCONFIRMED"}),
                }
            configs.append({
                "window_size": window,
                "threshold": threshold,
                "eligible_area_days": len(eligible_rows),
                "anomaly_area_days": len(anomaly_rows),
                "anomaly_proportion": round(len(anomaly_rows) / len(eligible_rows), 6) if eligible_rows else 0.0,
                "regional_signal_days": len(regional_days),
                "review_required_days": len(review_days),
                "representative_dec_18_20": rep_details,
                "all_three_representative_days_review_required": all(
                    rep_details[d]["review_required"] for d in representative_dates
                ),
                "review_dates": [a["date"] for a in review_days],
                "anomaly_area_day_keys": sorted(
                    (r["date"], r.get("mod_zcta") or r.get("hospital_id"))
                    for r in anomaly_rows
                ),
            })

    # Pairwise agreement on eligible area-day anomaly flags (Jaccard + exact agreement)
    pairwise = []
    universe_keys = sorted({
        (o["date"], o.get("mod_zcta")) for obs in observations_by_area.values() for o in obs
        if common_start <= o["date"] <= common_end
    })
    for i, ca in enumerate(configs):
        for cb in configs[i + 1:]:
            sa = set(ca["anomaly_area_day_keys"])
            sb = set(cb["anomaly_area_day_keys"])
            inter = len(sa & sb)
            union = len(sa | sb)
            union_all = len(universe_keys)
            agree = union_all - len(sa ^ sb)
            pairwise.append({
                "a": f"w{ca['window_size']}_t{ca['threshold']}",
                "b": f"w{cb['window_size']}_t{cb['threshold']}",
                "jaccard_anomaly_area_days": round(inter / union, 6) if union else 1.0,
                "agreement_all_area_days": round(agree / union_all, 6) if union_all else 1.0,
            })

    return {
        "analysis_type": "Offline descriptive sensitivity analysis; not outbreak ground truth",
        "common_evaluation_period": {"start": common_start, "end": common_end, "dates": len(set(all_dates) - set(all_dates[:max_window]))},
        "areas": sorted(observations_by_area.keys()),
        "calendar_consecutiveness": calendar,
        "unchanged_settings": {"min_supporting_areas": 2, "persistence_days": 2, "persistence_window": 3},
        "default_configuration": {"window_size": 21, "threshold": 3.5},
        "configurations": configs,
        "pairwise_agreement": pairwise,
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
