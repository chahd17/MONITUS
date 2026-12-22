#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MONITUS Command Center.

A public-health operations view over the existing, unchanged detection
pipeline: robust individual anomalies, cross-hospital corroboration and
deterministic alert verification. Every number shown here is computed from
synthetic scenario data by those engines; nothing is estimated or invented.

Launch:
    .venv\\Scripts\\python.exe -m streamlit run demo\\dashboard.py

The branded light and dark palettes are shared by the page shell and charts.
"""

from __future__ import annotations

import html
import sys
from collections import Counter
from collections.abc import Mapping, MutableMapping
from datetime import date, timedelta
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from ai_service.anomaly_detector import AnomalyDetector
from ai_service.regional_detector import RegionalDetector
from ai_service.alert_verifier import AlertVerifier
from demo.historical_replay import render_historical_replay
from demo.theme import (
    DEFAULT_THEME, GREEN, HEDERA, THEMES, icon, local_image_data_uri, stylesheet,
)
from hedera_hcs.query import EvidenceQuery, build_evidence_query
from demo.evidence_adapter import (
    EXPECTED_NETWORK,
    EVIDENCE_DISPLAY_STATES,
    EVIDENCE_PUBLIC_FIELDS,
    EVIDENCE_RECORD_SCHEMA_VERSION,
    PROVENANCE_NOTES,
    ReadOnlyHederaEvidenceProvider,
    evaluate_evidence_record,
)


DATA_DIR = PROJECT_ROOT / "data" / "synthetic"
CONFIG_PATH = PROJECT_ROOT / ".streamlit" / "config.toml"

# Local branding assets. The original files are never modified or replaced.
# If the official asset set is absent, a typographic wordmark is used instead;
# no external image URL and no invented logo is ever introduced.
ASSETS_DIR = PROJECT_ROOT / "assets" / "branding"
LOGO_ORIGINAL = ASSETS_DIR / "monitus_logo.jpg"
LOGO_TRANSPARENT = ASSETS_DIR / "monitus_logo_transparent.png"
LOGO_SYMBOL = ASSETS_DIR / "monitus_symbol.png"
FAVICON = ASSETS_DIR / "favicon.png"

HOSPITALS = {
    "HOSP_TUN": "Tunis",
    "HOSP_SOU": "Sousse",
    "HOSP_SFX": "Sfax",
}

SCENARIOS = {
    "normal": (
        "Normal baseline",
        "Stable synthetic reporting. No anomalies or regional signals are expected.",
    ),
    "regional_outbreak": (
        "Regional outbreak",
        "Sustained synthetic increase at two sites, with corroboration and persistence checks.",
    ),
    "reporting_error": (
        "Reporting error",
        "Simulated one-day reporting spike at a single site.",
    ),
}

SECTIONS = (
    "Overview",
    "Hospital Network",
    "Incident Center",
    "Evidence & Audit",
    "Response Coordination",
)

SECTION_CONTEXT = {
    "Overview": "Surveillance intelligence",
    "Hospital Network": "Site monitoring",
    "Incident Center": "Signal investigation",
    "Evidence & Audit": "Hedera testnet · Read-only",
    "Response Coordination": "Human-led simulation",
}

JURY_STOPS = (
    ("Normal baseline", "Overview", "normal", "Start with reporting that produces no flagged signal."),
    ("Reporting error", "Overview", "reporting_error", "Compare a single-site spike with the regional criterion."),
    ("Regional signal", "Overview", "regional_outbreak", "See how corroboration and persistence lead to human review."),
    ("Investigate the anchored assessment", "Incident Center", "regional_outbreak", "Open the exact assessment matched to the public proof, rather than the Overview priority."),
    ("Inspect the Hedera proof", "Evidence & Audit", "regional_outbreak", "Review provenance. Use the explicit read-only Mirror Node action to request live verification."),
    ("Try simulated coordination", "Response Coordination", "regional_outbreak", "Try both acknowledgement controls. No response is dispatched or recorded."),
)

# Detection parameters are displayed in the interface and must match the
# engines instantiated below. No threshold is tuned inside the dashboard.
WINDOW_SIZE = 21
ANOMALY_THRESHOLD = 3.5
MIN_SUPPORTING_HOSPITALS = 2
PERSISTENCE_DAYS = 2
PERSISTENCE_WINDOW = 3
INDICATOR_LABEL = "Respiratory cases (synthetic aggregate)"

STATUS_META = {
    "REGIONAL_SIGNAL_REQUIRES_REVIEW": {
        "label": "Review required",
        "tone": "critical",
        "short": "Multi-site signal with persistence; requires human review.",
    },
    "REGIONAL_SIGNAL_UNCONFIRMED": {
        "label": "Unconfirmed",
        "tone": "warning",
        "short": "Multi-site signal without enough persistence.",
    },
    "ISOLATED_ANOMALY": {
        "label": "Isolated anomaly",
        "tone": "info",
        "short": "Single-site anomaly; no regional corroboration.",
    },
    "NORMAL": {
        "label": "Normal",
        "tone": "ok",
        "short": "No anomaly on this date.",
    },
}

SEVERITY_ORDER = (
    "REGIONAL_SIGNAL_REQUIRES_REVIEW",
    "REGIONAL_SIGNAL_UNCONFIRMED",
    "ISOLATED_ANOMALY",
)

# Jointly ratified shared evidence contract. The
# dashboard renders only provider-supplied fields after an exact query gate.
# See docs/HEDERA_EVIDENCE_CONTRACT.md for the authoritative current document.
EVIDENCE_SCHEMA_VERSION = "monitus.evidence-record.v1"
EVIDENCE_CONTRACT_STATUS = "RATIFIED · joint owner approval"
EVIDENCE_STATES = EVIDENCE_DISPLAY_STATES
EVIDENCE_OPTIONAL_FIELDS = EVIDENCE_PUBLIC_FIELDS
EVIDENCE_STATE_META = {
    "missing": {
        "label": "Hedera integration pending",
        "tone": "info",
        "detail": (
            "No exact evidence record was found. No transaction ID, "
            "consensus time or verification result is shown."
        ),
    },
    "unavailable": {
        "label": "Evidence unavailable",
        "tone": "warning",
        "detail": (
            "Hedera evidence could not be used, or required metadata is absent. "
            "Detection and all other views remain fully available."
        ),
    },
    "pending": {
        "label": "Evidence pending",
        "tone": "warning",
        "detail": "The exact-query provider reports that verification is pending.",
    },
    "submitted": {
        "label": "Submitted, not verified",
        "tone": "info",
        "detail": "The provider reports a submission. Submission is not proof.",
    },
    "verified": {
        "label": "Evidence verified",
        "tone": "ok",
        "detail": (
            "Exact date, scenario, incident identity and locally derived payload "
            "hash matched, with valid network, provenance and metadata."
        ),
    },
    "simulated": {
        "label": "Offline simulation",
        "tone": "warning",
        "detail": (
            "The provider returned offline simulated evidence. This is not "
            "genuine blockchain proof."
        ),
    },
    "mismatch": {
        "label": "Evidence mismatch",
        "tone": "critical",
        "detail": (
            "The provider response conflicts with the exact query, canonical "
            "schema, network or authoritative integrity checks."
        ),
    },
    "failed": {
        "label": "Verification failed",
        "tone": "critical",
        "detail": "The provider reports a failed verification. No success is implied.",
    },
}
EVIDENCE_FIELD_LABELS = {
    "schema_version": "Provider schema",
    "incident_id": "Incident ID",
    "assessment_date": "Assessment date",
    "scenario": "Scenario",
    "payload_hash": "Canonical payload hash",
    "upstream_evidence_hash": "Upstream evidence hash",
    "evidence_version": "Evidence version",
    "network": "Network",
    "source": "Source",
    "verification_status": "Provider verification status",
    "transaction_id": "Transaction ID",
    "topic_id": "Topic ID",
    "sequence_number": "Sequence number",
    "consensus_timestamp": "Consensus timestamp",
    "explorer_url": "Explorer link",
    "mirror_node_url": "Mirror Node proof link",
    "verified_at": "Verification timestamp",
    "last_error": "Provider detail",
    "canonical_schema_version": "Canonical schema version",
    "verification_provenance": "Verification provenance",
}

# Fixed topology positions: no invented geography, only the real hospital IDs.
NETWORK_POSITIONS = {
    "HOSP_TUN": (0.0, 0.5),
    "HOSP_SOU": (1.0, 0.85),
    "HOSP_SFX": (1.0, 0.15),
}

# ---------------------------------------------------------------------------
# Data layer: pure functions, reusable by tests and by the cached view layer.
# ---------------------------------------------------------------------------

def scenario_path(scenario: str) -> Path:
    """Return the synthetic CSV path for a known scenario."""
    if scenario not in SCENARIOS:
        raise ValueError(f"Unknown scenario: {scenario}")
    return DATA_DIR / f"{scenario}.csv"


def compute_scenario(scenario: str) -> Dict:
    """Run the three existing engines on one synthetic scenario.

    The returned assessments are the verifier's own output; no status or count
    is rewritten here.
    """
    path = scenario_path(scenario)
    if not path.exists():
        return {
            "scenario": scenario,
            "available": False,
            "csv_path": str(path),
            "individual": {},
            "regional_reports": [],
            "assessments": [],
        }

    detector = AnomalyDetector(
        window_size=WINDOW_SIZE, threshold=ANOMALY_THRESHOLD
    )
    regional_detector = RegionalDetector(
        min_supporting_hospitals=MIN_SUPPORTING_HOSPITALS
    )
    verifier = AlertVerifier(
        persistence_days=PERSISTENCE_DAYS,
        persistence_window=PERSISTENCE_WINDOW,
    )

    individual = detector.analyze_file(path)
    regional_reports = regional_detector.corroborate(individual)
    assessments = verifier.verify(regional_reports, individual)

    return {
        "scenario": scenario,
        "available": True,
        "csv_path": str(path),
        "individual": individual,
        "regional_reports": regional_reports,
        "assessments": assessments,
    }


@st.cache_data(show_spinner=False)
def load_scenario(scenario: str) -> Dict:
    """Cache the deterministic scenario computation across widget reruns."""
    return compute_scenario(scenario)


def human_status(status: str) -> Tuple[str, str]:
    """Return a readable status label and its visual tone."""
    meta = STATUS_META.get(
        status,
        {"label": status.replace("_", " ").title(), "tone": "neutral"},
    )
    return meta["label"], meta["tone"]


def summarize(data: Dict) -> Dict:
    """Derive display metrics from real engine outputs only."""
    individual: Dict[str, List[Dict]] = data.get("individual", {})
    assessments: List[Dict] = data.get("assessments", [])
    reports: List[Dict] = data.get("regional_reports", [])

    status_counts = Counter(item["status"] for item in assessments)
    flags = {
        hid: sum(1 for row in rows if row.get("anomaly_flag", False))
        for hid, rows in individual.items()
    }
    evaluated_days = max((len(rows) for rows in individual.values()), default=0)
    dates = sorted(
        row["date"]
        for rows in individual.values()
        for row in rows
        if row.get("date")
    )

    priority = None
    for wanted in SEVERITY_ORDER:
        for item in sorted(assessments, key=lambda x: x["date"], reverse=True):
            if item["status"] == wanted:
                priority = item
                break
        if priority is not None:
            break

    warnings = sum(len(item.get("data_quality_warnings", [])) for item in assessments)

    return {
        "sites": len(individual),
        "evaluated_days": evaluated_days,
        "flags_by_hospital": flags,
        "total_flags": sum(flags.values()),
        "regional_days": sum(1 for item in reports if item.get("regional_signal")),
        "review_required": status_counts["REGIONAL_SIGNAL_REQUIRES_REVIEW"],
        "unconfirmed": status_counts["REGIONAL_SIGNAL_UNCONFIRMED"],
        "isolated": status_counts["ISOLATED_ANOMALY"],
        "priority": priority,
        "warnings": warnings,
        "first_date": dates[0] if dates else None,
        "last_date": dates[-1] if dates else None,
    }


def hospital_frame(individual: Dict[str, List[Dict]], hospital_id: str) -> pd.DataFrame:
    """Build a date-sorted frame from one hospital's detector results."""
    columns = [
        "date",
        "observed_cases",
        "baseline_median",
        "anomaly_score",
        "anomaly_flag",
    ]
    rows = individual.get(hospital_id, [])
    if not rows:
        return pd.DataFrame(columns=columns)
    frame = pd.DataFrame(rows)[columns].copy()
    frame["date"] = pd.to_datetime(frame["date"])
    return frame.sort_values("date").reset_index(drop=True)


def flagged_frame(assessments: List[Dict]) -> pd.DataFrame:
    """Compact table of dates that are not NORMAL."""
    rows = []
    for item in assessments:
        if item["status"] == "NORMAL":
            continue
        label, _ = human_status(item["status"])
        rows.append(
            {
                "Date": item["date"],
                "Status": label,
                "Sites": item["num_supporting_sites"],
                "Evidence days": len(item.get("evidence_dates", [])),
            }
        )
    return pd.DataFrame(
        rows, columns=["Date", "Status", "Sites", "Evidence days"]
    )


def signal_progression_frame(reports: List[Dict]) -> pd.DataFrame:
    """Daily corroboration counts straight from the regional detector."""
    rows = [
        {
            "Date": item["date"],
            "Supporting sites": item["num_supporting_sites"],
            "Hospitals": ", ".join(
                HOSPITALS.get(hid, hid) for hid in item["supporting_hospitals"]
            ),
        }
        for item in sorted(reports, key=lambda x: x["date"])
    ]
    return pd.DataFrame(
        rows, columns=["Date", "Supporting sites", "Hospitals"]
    )


def shared_flag_dates(individual: Dict[str, List[Dict]]) -> List[Tuple[str, str, List[str]]]:
    """Dates where two real hospitals were both flagged, per hospital pair."""
    by_hospital = {
        hid: {row["date"] for row in rows if row.get("anomaly_flag", False)}
        for hid, rows in individual.items()
    }
    ids = [hid for hid in HOSPITALS if hid in by_hospital]
    pairs = []
    for index, first in enumerate(ids):
        for second in ids[index + 1:]:
            shared = sorted(by_hospital[first] & by_hospital[second])
            pairs.append((first, second, shared))
    return pairs


def hospital_network_status(
    individual: Dict[str, List[Dict]], assessments: List[Dict]
) -> Dict[str, Dict[str, object]]:
    """Computed posture per hospital, using only real engine output."""
    flags = {
        hid: sum(1 for row in rows if row.get("anomaly_flag", False))
        for hid, rows in individual.items()
    }
    review_support = Counter()
    regional_support = set()
    for item in assessments:
        if item["status"] == "REGIONAL_SIGNAL_REQUIRES_REVIEW":
            review_support.update(item.get("supporting_hospitals", []))
        elif item["status"] == "REGIONAL_SIGNAL_UNCONFIRMED":
            regional_support.update(item.get("supporting_hospitals", []))
    result = {}
    for hid in HOSPITALS:
        if hid not in individual:
            continue
        if not individual[hid]:
            tone, label = "neutral", "No evaluated days"
        elif review_support[hid]:
            tone, label = "critical", "Supports review-required signal"
        elif hid in regional_support:
            tone, label = "warning", "Supports unconfirmed regional signal"
        elif flags[hid]:
            tone, label = "info", "Local anomaly only"
        else:
            tone, label = "ok", "No local anomaly flagged"
        result[hid] = {
            "tone": tone,
            "label": label,
            "flags": flags[hid],
            "review_days": review_support[hid],
        }
    return result


def group_check_counts(checks: List[str]) -> List[Tuple[str, int]]:
    """Group repeated deterministic checks for display without losing a count.

    The underlying assessment is never modified. Repeated per-hospital checks
    such as ``no_duplicates`` stay visible as ``no_duplicates × 2`` so the
    displayed number remains accurate.
    """
    counts = Counter(checks)
    ordered: List[str] = []
    for name in checks:
        if name not in ordered:
            ordered.append(name)
    return [(name, counts[name]) for name in ordered]


def scenario_comparison(
    loader: Callable[[str], Dict] = compute_scenario,
) -> List[Dict]:
    """Return the three-scenario false-alarm comparison from real outputs.

    Counting units stay separate: ``flagged_site_days`` is a hospital-day
    anomaly flag, ``regional_signal_days`` is a calendar date with at least two
    flagged hospitals, and the review/unconfirmed/isolated values are verifier
    assessment dates. Nothing here is estimated or hardcoded.
    """
    rows: List[Dict] = []
    for key in ("normal", "reporting_error", "regional_outbreak"):
        data = loader(key)
        summary = summarize(data)
        assessments = list(data.get("assessments", []))
        review = [
            item
            for item in assessments
            if item.get("status") == "REGIONAL_SIGNAL_REQUIRES_REVIEW"
        ]
        unconfirmed = [
            item
            for item in assessments
            if item.get("status") == "REGIONAL_SIGNAL_UNCONFIRMED"
        ]
        isolated = [
            item
            for item in assessments
            if item.get("status") == "ISOLATED_ANOMALY"
        ]
        representative = None
        for group in (review, unconfirmed, isolated):
            if group:
                representative = sorted(
                    group, key=lambda item: str(item.get("date"))
                )[0]
                break
        if not data.get("available"):
            headline = "Data unavailable"
        elif summary["review_required"]:
            headline = "Review required"
        elif summary["unconfirmed"]:
            headline = "Unconfirmed"
        elif summary["isolated"]:
            headline = "Isolated only"
        else:
            headline = "No signal"
        rows.append(
            {
                "scenario": key,
                "label": SCENARIOS[key][0],
                "available": bool(data.get("available")),
                "headline": headline,
                "flagged_site_days": summary["total_flags"],
                "regional_signal_days": summary["regional_days"],
                "review_required": summary["review_required"],
                "unconfirmed": summary["unconfirmed"],
                "isolated": summary["isolated"],
                "representative_date": (
                    str(representative["date"]) if representative else None
                ),
                "representative_status": (
                    str(representative.get("status")) if representative else None
                ),
                "representative_hospitals": (
                    list(representative.get("supporting_hospitals", []))
                    if representative
                    else []
                ),
                "first_date": summary["first_date"],
                "last_date": summary["last_date"],
            }
        )
    return rows


def default_inspection_date(assessments: List[Dict]) -> Optional[str]:
    """Pick a useful default date from real assessments, never a fixture.

    Prefer the first review-required date, then an isolated anomaly, then an
    unconfirmed signal, then the earliest available assessment.
    """
    ordered = sorted(
        (item for item in assessments if item.get("date")),
        key=lambda item: str(item["date"]),
    )
    for status in (
        "REGIONAL_SIGNAL_REQUIRES_REVIEW",
        "ISOLATED_ANOMALY",
        "REGIONAL_SIGNAL_UNCONFIRMED",
    ):
        for item in ordered:
            if item.get("status") == status:
                return str(item["date"])
    return str(ordered[0]["date"]) if ordered else None


def resolve_selected_date(
    options: List[str], current: Optional[str], default: Optional[str]
) -> Optional[str]:
    """Keep a shared selection only while it exists in the current view."""
    if isinstance(current, str) and current in options:
        return current
    if isinstance(default, str) and default in options:
        return default
    return options[0] if options else None


def incident_investigation(data: Dict, assessment_date: str) -> Optional[Dict]:
    """Join one real assessment with detector, corroboration and verifier data.

    Only values already produced by the existing engines are returned. A value
    the pipeline did not provide stays ``None`` so the interface can say it is
    unavailable instead of inventing a score, baseline or threshold.
    """
    assessments = list(data.get("assessments", []))
    assessment = next(
        (
            item
            for item in assessments
            if str(item.get("date")) == str(assessment_date)
        ),
        None,
    )
    if assessment is None:
        return None

    individual: Dict[str, List[Dict]] = data.get("individual", {}) or {}
    reports: List[Dict] = data.get("regional_reports", []) or []
    report = next(
        (
            item
            for item in reports
            if str(item.get("date")) == str(assessment_date)
        ),
        None,
    )
    details = (report or {}).get("supporting_hospital_details", {}) or {}
    supporting = [str(hid) for hid in assessment.get("supporting_hospitals", [])]

    hospitals: List[Dict] = []
    for hid, city in HOSPITALS.items():
        if hid not in individual:
            continue
        row = next(
            (
                item
                for item in individual.get(hid, [])
                if str(item.get("date")) == str(assessment_date)
            ),
            None,
        )
        detail = details.get(hid, {}) if isinstance(details, Mapping) else {}
        score = row.get("anomaly_score") if row else detail.get("anomaly_score")
        baseline = (
            row.get("baseline_median") if row else detail.get("baseline_median")
        )
        mad = row.get("mad") if row else detail.get("mad")
        observed = (
            row.get("observed_cases") if row else detail.get("observed_cases")
        )
        hospitals.append(
            {
                "hospital_id": hid,
                "city": city,
                "observed_cases": observed,
                "baseline_median": baseline,
                "mad": mad,
                "anomaly_score": score,
                "threshold": ANOMALY_THRESHOLD,
                "exceeded_threshold": (
                    score is not None and float(score) > ANOMALY_THRESHOLD
                ),
                "contributing": hid in supporting,
            }
        )

    assessment_day = date.fromisoformat(str(assessment_date))
    window_start = assessment_day - timedelta(days=PERSISTENCE_WINDOW - 1)
    persistence_dates: List[str] = []
    for item in reports:
        raw_date = item.get("date")
        if not raw_date:
            continue
        try:
            item_day = date.fromisoformat(str(raw_date))
        except ValueError:
            continue
        if (
            window_start <= item_day <= assessment_day
            and item.get("regional_signal", False)
        ):
            persistence_dates.append(str(raw_date))
    persistence_dates = sorted(persistence_dates)

    return {
        "assessment": assessment,
        "date": str(assessment_date),
        "status": str(assessment.get("status", "")),
        "explanation": str(assessment.get("explanation", "")),
        "supporting_hospitals": supporting,
        "supporting_names": [HOSPITALS.get(hid, hid) for hid in supporting],
        "non_supporting_names": [
            city for hid, city in HOSPITALS.items() if hid not in supporting
        ],
        "quorum_required": MIN_SUPPORTING_HOSPITALS,
        "quorum_met": len(supporting) >= MIN_SUPPORTING_HOSPITALS,
        "hospitals": hospitals,
        "indicator": INDICATOR_LABEL,
        "persistence_window": PERSISTENCE_WINDOW,
        "persistence_required": PERSISTENCE_DAYS,
        "persistence_window_start": window_start.isoformat(),
        "persistence_dates": persistence_dates,
        "evidence_dates": [
            str(item) for item in assessment.get("evidence_dates", [])
        ],
        "persistence_met": len(persistence_dates) >= PERSISTENCE_DAYS,
        "checks_passed": group_check_counts(
            [str(item) for item in assessment.get("checks_passed", [])]
        ),
        "checks_failed": group_check_counts(
            [str(item) for item in assessment.get("checks_failed", [])]
        ),
        "data_quality_warnings": [
            str(item) for item in assessment.get("data_quality_warnings", [])
        ],
    }


def response_simulation_state(local: bool, network: bool) -> str:
    """Return the demonstration-only response state for the two human steps."""
    if local and network:
        return "Both simulated steps acknowledged"
    return "Awaiting simulated steps"


def chart_layout(height: int = 340, mode: str = DEFAULT_THEME) -> Dict:
    """Common Plotly layout using the selected MONITUS palette."""
    colors = THEMES[mode]
    return {
        "template": "none",
        "height": height,
        "margin": {"l": 12, "r": 28, "t": 40, "b": 65},
        "paper_bgcolor": colors["surface"],
        "plot_bgcolor": colors["surface"],
        "font": {
            "color": colors["text"],
            "size": 12,
            "family": "Segoe UI, Arial, sans-serif",
        },
        "hoverlabel": {
            "bgcolor": colors["surface"],
            "bordercolor": colors["primary"],
            "font": {"color": colors["text"], "size": 12},
        },
        "legend": {
            "orientation": "h",
            "y": -0.27,
            "yanchor": "top",
            "x": 0,
            "bgcolor": colors["surface"],
            "font": {"size": 11, "color": colors["text"]},
        },
    }


def timeseries_figure(
    frame: pd.DataFrame, hospital_id: str, city: str, show_baseline: bool = True,
    *, mode: str = DEFAULT_THEME,
) -> go.Figure:
    """Plot observed cases, rolling median and flagged anomalies."""
    colors = THEMES[mode]
    fig = go.Figure()

    if frame.empty:
        fig.update_layout(
            **chart_layout(340, mode),
            xaxis={"visible": False},
            yaxis={"visible": False},
            annotations=[
                {
                    "text": "No evaluated observations for this site.",
                    "x": 0.5,
                    "y": 0.5,
                    "xref": "paper",
                    "yref": "paper",
                    "showarrow": False,
                    "font": {"size": 14, "color": colors["muted"]},
                }
            ],
        )
        return fig

    fig.add_trace(
        go.Scatter(
            x=frame["date"],
            y=frame["observed_cases"],
            mode="lines",
            name="Observed",
            line={"color": colors["observed"], "width": 2.7},
            fill="tozeroy",
            fillcolor=colors["panel-accent"],
            hovertemplate="%{x|%d %b %Y}<br>Observed cases: %{y}<extra></extra>",
        )
    )

    if show_baseline and "baseline_median" in frame.columns:
        fig.add_trace(
            go.Scatter(
                x=frame["date"],
                y=frame["baseline_median"],
                mode="lines",
                name=f"{WINDOW_SIZE}-day median",
                line={"color": colors["baseline"], "width": 2, "dash": "dot"},
                hovertemplate="%{x|%d %b %Y}<br>Median: %{y:.1f}<extra></extra>",
            )
        )

    flagged = frame[frame["anomaly_flag"] == True]  # noqa: E712
    if not flagged.empty:
        fig.add_trace(
            go.Scatter(
                x=flagged["date"],
                y=flagged["observed_cases"],
                mode="markers",
                name="Flagged",
                marker={
                    "color": HEDERA,
                    "size": 11,
                    "symbol": "diamond",
                    "line": {"color": colors["heading"], "width": 2},
                },
                customdata=flagged["anomaly_score"],
                hovertemplate=(
                    "%{x|%d %b %Y}<br>Cases: %{y}<br>"
                    "Robust score (unitless): %{customdata:.2f}<extra></extra>"
                ),
            )
        )

    fig.update_layout(
        **chart_layout(340, mode),
        hovermode="x unified",
        title={
            "text": f"{city} · {hospital_id}",
            "x": 0.04,
            "y": 0.97,
            "font": {"size": 13, "color": colors["heading"]},
        },
    )
    fig.update_xaxes(
        automargin=True,
        showgrid=False,
        linecolor=colors["grid"],
        tickfont={"color": colors["text"], "size": 11},
        tickformat="%d %b",
        nticks=6,
        title_text="Observation date",
    )
    fig.update_yaxes(
        automargin=True,
        gridcolor=colors["grid"],
        zeroline=False,
        tickfont={"color": colors["text"], "size": 11},
        title_text="Respiratory cases / day",
        title_font={"size": 11, "color": colors["muted"]},
    )
    return fig


def signal_progression_figure(reports: List[Dict], *, mode: str = DEFAULT_THEME) -> go.Figure:
    """Compact daily corroboration chart from regional detector output."""
    colors = THEMES[mode]
    frame = signal_progression_frame(reports)
    fig = go.Figure()
    if frame.empty:
        fig.update_layout(
            **chart_layout(240, mode),
            xaxis={"visible": False},
            yaxis={"visible": False},
            annotations=[
                {
                    "text": "No cross-hospital signal in this scenario.",
                    "x": 0.5,
                    "y": 0.5,
                    "xref": "paper",
                    "yref": "paper",
                    "showarrow": False,
                    "font": {"size": 13, "color": colors["muted"]},
                }
            ],
        )
        return fig
    bar_colors = [
        colors["observed"] if count >= MIN_SUPPORTING_HOSPITALS else HEDERA
        for count in frame["Supporting sites"]
    ]
    fig.add_trace(
        go.Bar(
            x=frame["Date"],
            y=frame["Supporting sites"],
            marker={"color": bar_colors},
            customdata=frame["Hospitals"],
            name="Supporting sites",
            hovertemplate=(
                "%{x|%d %b %Y}<br>Sites: %{y}<br>%{customdata}<extra></extra>"
            ),
        )
    )
    fig.add_hline(
        y=MIN_SUPPORTING_HOSPITALS,
        line={"color": colors["baseline"], "dash": "dash", "width": 1.5},
    )
    fig.update_layout(
        **chart_layout(265, mode),
        barcornerradius=4,
        title={
            "text": "Same-day corroboration",
            "x": 0.04,
            "xanchor": "left",
            "y": 0.96,
            "font": {"size": 13, "color": colors["heading"]},
        },
        showlegend=False,
        bargap=0.35,
    )
    fig.update_xaxes(
        automargin=True,
        showgrid=False,
        tickfont={"color": colors["text"], "size": 10},
        tickformat="%d %b",
        nticks=5,
        title_text="Assessment date",
    )
    fig.update_yaxes(
        automargin=True,
        gridcolor=colors["grid"],
        tickfont={"color": colors["text"], "size": 10},
        dtick=1,
        range=[0, max(MIN_SUPPORTING_HOSPITALS, max(frame["Supporting sites"])) + 0.5],
        title_text="Flagged hospitals",
        title_font={"size": 10, "color": colors["muted"]},
    )
    return fig


def robust_score_figure(frame: pd.DataFrame, city: str, mode: str) -> go.Figure:
    """Plot the detector's score on a separate scale from respiratory cases."""
    colors = THEMES[mode]
    fig = go.Figure(layout=chart_layout(340, mode))
    fig.update_layout(showlegend=False, title_text=f"{city} · Robust score")
    if frame.empty:
        fig.add_annotation(text="No evaluated observations", x=.5, y=.5,
                           xref="paper", yref="paper", showarrow=False)
        return fig
    fig.add_trace(go.Scatter(
        x=frame["date"], y=frame["anomaly_score"], mode="lines",
        line={"color": colors["observed"], "width": 2.5},
        hovertemplate="%{x|%d %b %Y}<br>Score: %{y:.2f}<extra></extra>",
    ))
    flagged = frame[frame["anomaly_flag"]]
    fig.add_trace(go.Scatter(
        x=flagged["date"], y=flagged["anomaly_score"], mode="markers",
        marker={"symbol": "diamond", "size": 9, "color": colors["critical"]},
        hovertemplate="%{x|%d %b %Y}<br>Flagged score: %{y:.2f}<extra></extra>",
    ))
    fig.add_hline(y=ANOMALY_THRESHOLD, line={"color": colors["baseline"], "dash": "dash"})
    fig.update_xaxes(title_text="Observation date", tickformat="%d %b", nticks=6, automargin=True)
    fig.update_yaxes(title_text="Robust score (unitless)", gridcolor=colors["grid"], automargin=True)
    return fig


def network_figure(
    individual: Dict[str, List[Dict]], assessments: List[Dict], *,
    mode: str = DEFAULT_THEME, compact: bool = False,
) -> go.Figure:
    """Topology of the three real hospital IDs and their shared flagged dates."""
    colors = THEMES[mode]
    fig = go.Figure()
    height = 176 if compact else 260
    if not individual:
        fig.update_layout(
            **chart_layout(height, mode),
            xaxis={"visible": False},
            yaxis={"visible": False},
            annotations=[
                {
                    "text": "No hospital network data available.",
                    "x": 0.5,
                    "y": 0.5,
                    "xref": "paper",
                    "yref": "paper",
                    "showarrow": False,
                    "font": {"size": 13, "color": colors["muted"]},
                }
            ],
        )
        return fig

    for first, second, shared in shared_flag_dates(individual):
        if not shared:
            continue
        x0, y0 = NETWORK_POSITIONS[first]
        x1, y1 = NETWORK_POSITIONS[second]
        fig.add_trace(
            go.Scatter(
                x=[x0, x1, None],
                y=[y0, y1, None],
                mode="lines",
                line={"color": colors["observed"], "width": min(5, 1.5 + len(shared) * .25)},
                hoverinfo="skip",
                showlegend=False,
            )
        )
        fig.add_trace(
            go.Scatter(
                x=[(x0 + x1) / 2],
                y=[(y0 + y1) / 2],
                mode="markers+text",
                text=[f"{len(shared)} shared day{'s' if len(shared) != 1 else ''}"],
                textposition="top center",
                marker={"size": 6, "color": colors["observed"]},
                textfont={"color": colors["text"], "size": 11},
                customdata=[", ".join(shared)],
                hovertemplate="%{customdata}<extra></extra>",
                showlegend=False,
            )
        )

    status = hospital_network_status(individual, assessments)
    node_colors = []
    symbols = []
    labels = []
    custom = []
    xs = []
    ys = []
    for hid, (x, y) in NETWORK_POSITIONS.items():
        if hid not in individual:
            continue
        info = status[hid]
        node_color, symbol = {
            "critical": (colors["critical"], "diamond"),
            "warning": (colors["warning"], "triangle-up"),
            "info": (HEDERA, "square"),
            "ok": (GREEN, "circle"),
            "neutral": (colors["muted"], "circle-open"),
        }[info["tone"]]
        node_colors.append(node_color)
        symbols.append(symbol)
        labels.append(HOSPITALS[hid])
        custom.append(
            f"{info['label']}<br>{info['flags']} flagged days · {info['review_days']} review dates"
        )
        xs.append(x)
        ys.append(y)

    fig.add_trace(
        go.Scatter(
            x=xs,
            y=ys,
            mode="markers+text",
            marker={
                "size": 23,
                "color": node_colors,
                "symbol": symbols,
                "line": {"color": colors["surface"], "width": 3},
            },
            text=labels,
            textposition="top center",
            textfont={"color": colors["text"], "size": 11},
            customdata=custom,
            hovertemplate="%{text}<br>%{customdata}<extra></extra>",
            showlegend=False,
        )
    )
    fig.update_layout(
        **chart_layout(height, mode),
        title={
            "text": "Shared flagged dates · synthetic sites",
            "x": 0.04,
            "xanchor": "left",
            "y": 0.96,
            "font": {"size": 13, "color": colors["heading"]},
        },
        showlegend=False,
        xaxis={
            "visible": False,
            "range": [-0.35, 1.35],
        },
        yaxis={
            "visible": False,
            "range": [-0.1, 1.25],
        },
    )
    if compact:
        fig.update_layout(title_text="", margin={"l": 20, "r": 20, "t": 10, "b": 8})
    return fig


# Exact-query integration boundary. The provider is attached at runtime, never
# at import time, and receives the four-field EvidenceQuery derived from the
# real selected assessment. There is no date-only production lookup.
_evidence_provider: Optional[Callable[[EvidenceQuery], Optional[Mapping]]] = None


def set_evidence_provider(
    provider: Optional[Callable[[EvidenceQuery], Optional[Mapping]]],
) -> None:
    """Attach an exact-query provider, or detach it with ``None``."""
    global _evidence_provider
    if provider is not None and not callable(provider):
        raise TypeError("evidence provider must be callable or None")
    _evidence_provider = provider


def ensure_default_evidence_provider(state: Optional[MutableMapping] = None) -> None:
    """Attach the real credential-free provider when no test provider is set.

    Construction is lazy so importing the dashboard has no external side
    effects. If initialization fails the dashboard remains fully usable and
    simply reports missing evidence.
    """
    global _evidence_provider
    if _evidence_provider is not None:
        return
    try:
        provider = state.get("mu_evidence_provider") if state is not None else None
        if provider is None:
            provider = ReadOnlyHederaEvidenceProvider()
            if state is not None:
                state["mu_evidence_provider"] = provider
    except Exception:
        return
    _evidence_provider = provider


def hedera_evidence_for_assessment(
    assessment: Mapping,
    scenario: str,
    *,
    refresh: bool = False,
) -> Optional[Dict]:
    """Look up evidence using the exact shared four-field query."""
    query = build_evidence_query(assessment, scenario=scenario)
    if _evidence_provider is None:
        return None
    try:
        if isinstance(_evidence_provider, ReadOnlyHederaEvidenceProvider):
            raw = _evidence_provider.lookup_query(query, refresh=refresh)
        else:
            if refresh:
                provider_refresh = getattr(_evidence_provider, "refresh", None)
                if callable(provider_refresh):
                    provider_refresh()
            raw = _evidence_provider(query)
    except Exception as exc:
        return {
            "schema_version": EVIDENCE_RECORD_SCHEMA_VERSION,
            "verification_status": "unavailable",
            "network": None,
            "last_error": f"Provider read failed: {type(exc).__name__}",
        }
    return dict(raw) if isinstance(raw, Mapping) else raw


def evidence_readiness_label() -> str:
    """Truthful readiness indicator derived only from provider availability."""
    if _evidence_provider is None:
        return EVIDENCE_STATE_META["missing"]["label"]
    return "Exact-query evidence adapter connected · no claim fabricated"


def normalize_evidence(
    raw: Optional[object],
    query: Optional[EvidenceQuery] = None,
) -> Optional[Dict]:
    """Normalize and gate a provider response without inventing evidence."""
    return evaluate_evidence_record(raw, query, network=EXPECTED_NETWORK)


# ---------------------------------------------------------------------------
# Presentation helpers.
# ---------------------------------------------------------------------------

def render_grid(frame: pd.DataFrame, mode: str, *, column_config: Optional[Dict] = None) -> None:
    """Color the cell canvas through the public Styler API; keep grid tools."""
    colors = THEMES[mode]
    styled = frame.style.set_properties(
        **{"background-color": colors["surface"], "color": colors["text"]}
    )
    st.dataframe(styled, hide_index=True, width="stretch", column_config=column_config)


def option_from_query(value: object, options: Tuple[str, ...], default: str) -> str:
    """Accept a query parameter only when it names a known option."""
    return value if isinstance(value, str) and value in options else default


def apply_pending_navigation() -> None:
    """Apply a queued section/date change before sidebar widgets exist.

    Streamlit forbids writing a widget key after that widget was created, so
    buttons queue a plain key and this runs at the start of the next rerun.
    """
    requested_scenario = st.session_state.pop("mu_requested_scenario", None)
    if requested_scenario in SCENARIOS:
        st.session_state["mu_scenario"] = requested_scenario
        st.session_state["mu_last_scenario"] = requested_scenario
        st.session_state["mu_selected_date"] = None
    requested_date = st.session_state.pop("mu_requested_date", None)
    if requested_date:
        st.session_state["mu_selected_date"] = str(requested_date)
    requested_section = st.session_state.pop("mu_requested_section", None)
    if requested_section in SECTIONS:
        st.session_state["mu_section"] = requested_section
        st.session_state["mu_historical_replay"] = False


def request_navigation(
    section: str, assessment_date: Optional[str] = None, *, scenario: Optional[str] = None
) -> None:
    """Queue cross-section navigation while keeping the selected incident."""
    if section in SECTIONS:
        st.session_state["mu_requested_section"] = section
    if assessment_date:
        st.session_state["mu_requested_date"] = str(assessment_date)
    if scenario in SCENARIOS:
        st.session_state["mu_requested_scenario"] = scenario
    st.rerun()


def select_shared_date(
    options: List[str], label: str, *, default: Optional[str] = None,
    format_func: Callable[[str], str] = str,
) -> str:
    """Render a date selector bound to the cross-section incident context."""
    choice = resolve_selected_date(
        options, st.session_state.get("mu_selected_date"), default
    )
    st.session_state["mu_selected_date"] = choice
    return st.selectbox(label, options, key="mu_selected_date", format_func=format_func)


def jury_proof_date(scenario: str) -> Optional[str]:
    """Find a portable proof by its exact query without a Mirror Node request."""
    provider = _evidence_provider
    if not isinstance(provider, ReadOnlyHederaEvidenceProvider):
        return None
    for assessment in load_scenario(scenario).get("assessments", []):
        query = build_evidence_query(assessment, scenario=scenario)
        if provider.service.get_matching_public_proof(query) is not None:
            return query.assessment_date
    return None


def render_jury_walkthrough() -> None:
    with st.sidebar.expander("Jury walkthrough"):
        stop = st.selectbox(
            "Jump to a step", range(len(JURY_STOPS)),
            format_func=lambda index: JURY_STOPS[index][0], key="mu_jury_stop",
        )
        _, section, scenario, instruction = JURY_STOPS[stop]
        st.caption(f"Step {stop + 1} of {len(JURY_STOPS)} · {instruction}")
        if st.button("Open walkthrough step", key="mu_jury_open", width="stretch"):
            try:
                assessment_date = jury_proof_date(scenario) if section != "Overview" else None
            except (OSError, ValueError):
                assessment_date = None
            if section != "Overview" and assessment_date is None:
                st.warning("No matching portable proof was found for this walkthrough.")
            else:
                request_navigation(section, assessment_date, scenario=scenario)


def render_sidebar() -> str:
    """Render navigation; keep query defaults and cross-page session state."""

    params = st.query_params
    section_default = option_from_query(
        params.get("section"), SECTIONS, SECTIONS[0]
    )
    scenario_default = option_from_query(
        params.get("scenario"), tuple(SCENARIOS), "regional_outbreak"
    )
    # Query parameters seed the widgets once. Session state then owns user
    # choices, so a later widget change is not reset by the original URL.
    if "mu_section" not in st.session_state:
        st.session_state["mu_section"] = section_default
    if "mu_scenario" not in st.session_state:
        st.session_state["mu_scenario"] = scenario_default
    symbol_mark = local_image_data_uri(LOGO_SYMBOL)
    mark_html = f'<img src="{symbol_mark}" alt="MONITUS symbol">' if symbol_mark else "M"
    st.sidebar.markdown(
        '<div class="mu-sidebar-brand">'
        f'<div class="mu-brand-mark">{mark_html}</div>'
        '<div><div class="mu-brand-name">MONITUS</div>'
        '<div class="mu-brand-sub">Surveillance intelligence</div></div></div>',
        unsafe_allow_html=True,
    )
    section = st.sidebar.radio("Workspace", SECTIONS, key="mu_section")
    render_jury_walkthrough()
    if st.sidebar.button(
        "Historical public aggregate replay",
        key="mu_open_historical_replay",
        width="stretch",
    ):
        st.session_state["mu_historical_replay"] = True
        st.rerun()
    st.sidebar.markdown(
        '<div class="mu-rail-note"><strong>Research prototype</strong>'
        '<span>Statistical signals for human review</span></div>', unsafe_allow_html=True,
    )
    return section


def render_workspace(section: str) -> Tuple[str, str, Dict, Dict]:
    """Keep scenario and theme next to the title and its evaluated period."""
    with st.container(key="mu_workspace"):
        title_col, scenario_col, theme_col = st.columns([2.35, 1.23, .82], vertical_alignment="center")
        with title_col:
            heading = st.empty()
        with scenario_col:
            scenario = st.selectbox(
                "Scenario", list(SCENARIOS),
                format_func=lambda key: SCENARIOS[key][0], key="mu_scenario",
            )
        with theme_col:
            mode = st.radio(
                "Appearance", tuple(THEMES), horizontal=True,
                index=tuple(THEMES).index(DEFAULT_THEME), key="mu_theme",
            )
    data = load_scenario(scenario)
    summary = summarize(data)
    period = ""
    if summary["first_date"] and summary["last_date"]:
        start = date.fromisoformat(summary["first_date"])
        end = date.fromisoformat(summary["last_date"])
        period = f'<span title="Evaluated period">{start:%d %b} – {end:%d %b %Y}</span>'
    heading.markdown(
        '<header class="mu-page-header">'
        f'<p class="mu-eyebrow">{SECTION_CONTEXT[section]}</p>'
        f"<h1>{html.escape(section)}</h1>"
        '<div class="mu-page-context"><span>Synthetic data · No patient data</span>'
        f"{period}</div></header>",
        unsafe_allow_html=True,
    )
    return scenario, mode, data, summary


def weekly_signal_counts(data: Dict, first_date: str, last_date: str) -> Tuple[List[int], List[int], List[int]]:
    """Sum detector output into seven-day bins starting on the first evaluated date."""
    start = date.fromisoformat(first_date)
    size = (date.fromisoformat(last_date) - start).days // 7 + 1
    local, regional, review = ([0] * size for _ in range(3))
    for report in data["regional_reports"]:
        index = (date.fromisoformat(report["date"]) - start).days // 7
        local[index] += report["num_supporting_sites"]
        regional[index] += int(report["regional_signal"])
    for assessment in data["assessments"]:
        if assessment["status"] == "REGIONAL_SIGNAL_REQUIRES_REVIEW":
            index = (date.fromisoformat(assessment["date"]) - start).days // 7
            review[index] += 1
    return local, regional, review


def mini_bars(values: List[int], label: str) -> str:
    if not values:
        return ""
    scale = max(1, max(values))
    step = 100 / len(values)
    bars = []
    for index, value in enumerate(values):
        height = 20 * value / scale
        bars.append(
            f'<rect x="{index * step:.2f}" y="{22 - height:.2f}" width="{step * .65:.2f}" '
            f'height="{height:.2f}" rx="1"/>'
        )
    title = html.escape(f"{label} per seven-day bin: {', '.join(map(str, values))}")
    return (
        f'<svg class="mu-microchart" viewBox="0 0 100 24" role="img" aria-label="{title}">'
        f'<title>{title}</title><path d="M0 22h100"/>{"".join(bars)}</svg>'
    )


def render_metrics(
    metrics: List[Tuple[str, object, str]], *,
    trends: Optional[List[List[int]]] = None, attention: int = 0,
) -> None:
    icons = ("hospital", "pulse", "network", "calendar")
    items = []
    for index, (label, value, detail) in enumerate(metrics):
        highlight = " attention" if attention and index == len(metrics) - 1 else ""
        chart = mini_bars(trends[index], label) if trends else ""
        chart = f'<dd class="mu-stat-detail mu-stat-trend">{chart}</dd>' if chart else ""
        items.append(
            f'<div class="mu-stat{highlight}">'
            f'<dt>{icon(icons[index])}{html.escape(label)}</dt>'
            f'<dd>{html.escape(str(value))}</dd>{chart}'
            f'<dd class="mu-stat-detail">{html.escape(detail)}</dd></div>'
        )
    st.markdown(f'<dl class="mu-stats">{"".join(items)}</dl>', unsafe_allow_html=True)


def panel_heading(title: str, glyph: str, description: str = "") -> None:
    detail = f"<p>{html.escape(description)}</p>" if description else ""
    st.markdown(
        '<header class="mu-panel-heading">'
        f'{icon(glyph)}<div><h2>{html.escape(title)}</h2>{detail}</div></header>',
        unsafe_allow_html=True,
    )


def render_embedded_plot(figure: go.Figure) -> None:
    figure.update_layout(paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)")
    st.plotly_chart(figure, width="stretch", theme=None, config={"displayModeBar": False})


def render_priority_assessment(data: Dict, priority: Optional[Dict]) -> None:
    if priority is None:
        with st.container(key="mu_priority"):
            panel_heading("No active signal", "pulse", "No local anomalies or regional signals were flagged in the evaluated observations.")
        return

    assessment_date = priority["date"]
    investigation = incident_investigation(data, assessment_date)
    label, tone = human_status(priority["status"])
    names = ", ".join(investigation["supporting_names"]) or "None"
    quorum = "Met" if investigation["quorum_met"] else "Not met"
    persistence = "Met" if investigation["persistence_met"] else "Not met"
    next_step = {
        "REGIONAL_SIGNAL_REQUIRES_REVIEW": "Human review required. No outbreak is confirmed.",
        "REGIONAL_SIGNAL_UNCONFIRMED": "Review the contributing sites; persistence is insufficient.",
        "ISOLATED_ANOMALY": "Review the local observation. The cause is undetermined.",
    }[priority["status"]]
    with st.container(key="mu_priority"):
        st.markdown(
            f'<div class="mu-priority {tone}">'
            '<div class="mu-priority-band">'
            f'{icon("pulse")}<div><p class="mu-eyebrow">Priority assessment</p>'
            f'<h2>{html.escape(label)}</h2></div>'
            f'<time datetime="{html.escape(assessment_date)}">{date.fromisoformat(assessment_date):%d %b}</time></div>'
            f'<p class="mu-priority-sites">{html.escape(names)}</p>'
            '<dl class="mu-priority-checks">'
            f'<div><dt>Same-day corroboration: {quorum.lower()}</dt>'
            f'<dd>{priority["num_supporting_sites"]}/{investigation["quorum_required"]}</dd><dd>Required sites</dd></div>'
            f'<div><dt>Persistence: {persistence.lower()}</dt>'
            f'<dd>{len(investigation["persistence_dates"])}/{investigation["persistence_required"]}</dd>'
            f'<dd>Regional days in {investigation["persistence_window"]} days</dd></div></dl>'
            f"<p>{html.escape(next_step)}</p></div>",
            unsafe_allow_html=True,
        )
        if st.button("Open incident investigation", key="overview_to_incident", type="primary"):
            request_navigation("Incident Center", assessment_date)


def render_site_status(status: Dict[str, Dict[str, object]]) -> None:
    rows = "".join(
        '<li>'
        f'{icon("hospital")}<div><strong>{HOSPITALS[hid]}</strong>'
        f'<span class="mu-status {info["tone"]}">{html.escape(str(info["label"]))}</span></div>'
        f'<span>{info["flags"]} flagged · {info["review_days"]} review dates</span>'
        "</li>"
        for hid, info in status.items()
    )
    if rows:
        st.markdown(f'<ul class="mu-summary-list">{rows}</ul>', unsafe_allow_html=True)


def render_scenario_comparison(data: Dict) -> None:
    def load_comparison_scenario(scenario: str) -> Dict:
        return data if scenario == data["scenario"] else load_scenario(scenario)

    comparison_rows = ""
    for row in scenario_comparison(load_comparison_scenario):
        current = row["scenario"] == data["scenario"]
        label = html.escape(row["label"])
        if row["available"]:
            detail = (
                '<dl class="mu-compare-stats">'
                f'<div><dt>Flagged hospital-days</dt><dd>{row["flagged_site_days"]}</dd></div>'
                f'<div><dt>Regional days</dt><dd>{row["regional_signal_days"]}</dd></div>'
                f'<div><dt>Review dates</dt><dd>{row["review_required"]}</dd></div></dl>'
                f'<p>{row["unconfirmed"]} unconfirmed · {row["isolated"]} isolated</p>'
            )
        else:
            detail = "<p>Scenario data unavailable.</p>"
        if row["representative_date"]:
            names = ", ".join(HOSPITALS.get(hid, hid) for hid in row["representative_hospitals"])
            detail += f'<p>Example: {row["representative_date"]} · {html.escape(names)}</p>'
        comparison_rows += (
            f'<li class="{"current" if current else ""}"><strong>{label}'
            f'{" · Selected" if current else ""}</strong><span>{html.escape(row["headline"])}</span>{detail}</li>'
        )
    st.markdown(
        f'<ul class="mu-comparison">{comparison_rows}</ul>',
        unsafe_allow_html=True,
    )


def render_overview(data: Dict, summary: Dict, mode: str = DEFAULT_THEME) -> None:
    """Compose the priority, measured activity and network as one workspace."""
    reports = data.get("regional_reports", [])
    individual = data.get("individual", {})
    assessments = data.get("assessments", [])
    trends = None
    if summary["first_date"] and summary["last_date"]:
        trends = [[], *weekly_signal_counts(data, summary["first_date"], summary["last_date"])]
    with st.container(key="mu_intelligence"):
        priority, network = st.columns([1.23, 1])
        with priority:
            render_priority_assessment(data, summary["priority"])
            render_metrics(
                [
                    ("Monitored hospitals", summary["sites"], "Synthetic sites"),
                    ("Anomalous hospital-days", summary["total_flags"], "Weekly totals"),
                    ("Regional signal days", summary["regional_days"], "Weekly totals"),
                    ("Dates requiring review", summary["review_required"], "Weekly totals"),
                ], trends=trends, attention=summary["review_required"],
            )
        with network:
            with st.container(key="mu_network_panel"):
                panel_heading("Cross-hospital footprint", "network", "Shared flagged dates across synthetic sites")
                render_embedded_plot(network_figure(individual, assessments, mode=mode, compact=True))
                render_site_status(hospital_network_status(individual, assessments))
                network_caption()
    with st.container(key="mu_activity_comparison"):
        activity, comparisons = st.columns([1.23, 1])
        with activity:
            with st.container(key="mu_activity_panel"):
                panel_heading("Regional activity", "pulse", "Same-day pattern across flagged sites")
                render_embedded_plot(signal_progression_figure(reports, mode=mode))
                st.caption(
                    f"The dashed line marks the {MIN_SUPPORTING_HOSPITALS}-site criterion. "
                    "Bars show dates with at least one flag."
                )
        with comparisons:
            with st.container(key="mu_scenarios_panel"):
                panel_heading("Scenario comparison", "calendar")
                render_scenario_comparison(data)
    if summary["warnings"]:
        st.caption(f'{summary["warnings"]} data-quality notes are available on the relevant incident assessments.')
    st.caption(f"{evidence_readiness_label()}. Integrity checks are separate from surveillance assessment.")


def network_caption() -> None:
    st.caption(
        "Nodes are synthetic sites. Links count same-day flags, not physical connections, "
        "transmission or patient movement. Site status is listed in text."
    )


def render_hospital_network(data: Dict, mode: str = DEFAULT_THEME) -> None:
    """Compare synthetic sites and inspect one hospital's daily observations."""
    individual: Dict[str, List[Dict]] = data.get("individual", {})
    hospital_options = [hid for hid in HOSPITALS if hid in individual]
    if not hospital_options:
        st.warning("No hospital observations are available for this scenario.")
        return

    assessments = data.get("assessments", [])
    status = hospital_network_status(individual, assessments)
    hospital_id = st.radio(
        "Select hospital", hospital_options, format_func=HOSPITALS.__getitem__,
        captions=[
            f'{status[hid]["label"]} · {status[hid]["flags"]} flagged days '
            f'· {status[hid]["review_days"]} review dates supported'
            for hid in hospital_options
        ],
        horizontal=True, key="mu_hospital",
    )
    city = HOSPITALS[hospital_id]
    frame = hospital_frame(individual, hospital_id)
    site = status[hospital_id]
    with st.container(key="mu_hospital_body"):
        trace_col, profile_col = st.columns([2.15, 1])
        with trace_col, st.container(key="mu_trace_panel"):
            panel_heading("Site analysis", "pulse")
            chart = st.radio(
                "Analysis view", ("Case counts", "Robust scores", "Shared dates"),
                horizontal=True, key="mu_hospital_chart", label_visibility="collapsed",
            )
            show_baseline = st.checkbox("Show rolling median", value=True, disabled=chart != "Case counts")
            if chart == "Shared dates":
                render_embedded_plot(network_figure(individual, assessments, mode=mode))
                network_caption()
            elif chart == "Robust scores":
                render_embedded_plot(robust_score_figure(frame, city, mode))
                st.caption(f"Dashed line: flag threshold > {ANOMALY_THRESHOLD}. Diamonds mark flagged scores.")
            else:
                render_embedded_plot(timeseries_figure(frame, hospital_id, city, show_baseline, mode=mode))
                st.caption(
                    f"Reference: median of the previous {WINDOW_SIZE} days. Diamonds mark flagged "
                    f"observations. The flag threshold is a unitless score > {ANOMALY_THRESHOLD}."
                )
        with profile_col, st.container(key="mu_site_profile"):
            panel_heading(city, "hospital", hospital_id)
            st.markdown(
                f'<p class="mu-site-context"><strong>{city}</strong> · '
                f'<span class="mu-status {site["tone"]}">{site["label"]}</span>'
                f' · {site["review_days"]} review-required dates supported</p>',
                unsafe_allow_html=True,
            )
            scores = _format_number(frame["anomaly_score"].max() if not frame.empty else None)
            render_metrics([
                ("Evaluated days", len(frame), "Days with enough history"),
                ("Flagged days", site["flags"], "Local anomalies"),
                ("Highest robust score", scores, "Dimensionless"),
            ])

    flagged = frame[frame["anomaly_flag"]] if not frame.empty else frame
    panel_heading("Flagged observations", "calendar", "Observed cases, rolling reference and robust score")
    if frame.empty:
        st.info("No observations were evaluated at this site.")
    elif flagged.empty:
        st.info("No individual anomaly was flagged at this site in this scenario.")
    else:
        table = pd.DataFrame(
            {
                "Date": flagged["date"].dt.strftime("%Y-%m-%d"),
                "Observed cases": flagged["observed_cases"].astype(int),
                "Reference median (cases)": flagged["baseline_median"],
                "Robust score (unitless)": flagged["anomaly_score"],
            }
        )
        render_grid(
            table,
            mode,
            column_config={
                "Reference median (cases)": st.column_config.NumberColumn(format="%.1f"),
                "Robust score (unitless)": st.column_config.NumberColumn(format="%.2f"),
            },
        )


def _format_number(value: object, digits: int = 2) -> str:
    """Format a real numeric value, or state that it is unavailable."""
    if value is None:
        return "n/a"
    try:
        return f"{float(value):.{digits}f}"
    except (TypeError, ValueError):
        return "n/a"


def _format_check_groups(groups: List[Tuple[str, int]]) -> str:
    """Render grouped check counts without collapsing repeated checks."""
    return (
        ", ".join(
            f"{name} × {count}" if count > 1 else name for name, count in groups
        )
        or "none"
    )


def render_sequence(stages: List[Tuple[str, str, str]]) -> None:
    items = "".join(
        f"<li><span>{html.escape(label)}</span><strong>{html.escape(result)}</strong>"
        f"<p>{html.escape(detail)}</p></li>"
        for label, result, detail in stages
    )
    st.markdown(f'<ol class="mu-sequence">{items}</ol>', unsafe_allow_html=True)


def render_score_comparison(hospitals: List[Dict]) -> None:
    scores = [row["anomaly_score"] for row in hospitals if row["anomaly_score"] is not None]
    if not scores:
        return
    minimum = min(0, *scores)
    maximum = max(ANOMALY_THRESHOLD + 1, *scores)
    threshold = 100 * (ANOMALY_THRESHOLD - minimum) / (maximum - minimum)
    items = []
    for site in hospitals:
        score = site["anomaly_score"]
        if score is None:
            continue
        position = 100 * (score - minimum) / (maximum - minimum)
        role = "Contributing" if site["contributing"] else "Not contributing"
        tone = "critical" if site["contributing"] else "info"
        items.append(
            f'<li><div class="mu-score-site">{icon("hospital")}<div><strong>{html.escape(site["city"])}</strong>'
            f'<small>{role}</small></div></div>'
            f'<dl class="mu-observation"><div><dt>Observed</dt><dd>{_format_number(site["observed_cases"], 0)}</dd></div>'
            f'<div><dt>Median</dt><dd>{_format_number(site["baseline_median"], 1)}</dd></div></dl>'
            f'<div class="mu-score-value"><strong class="mu-mono">{_format_number(score)}</strong>'
            f'<small>Robust score</small><span class="mu-score-track {tone}" '
            f'style="--threshold:{threshold:.2f}%;--position:{position:.2f}%" aria-hidden="true"></span></div></li>'
        )
    st.markdown(
        f'<ul class="mu-score-list">{"".join(items)}</ul>',
        unsafe_allow_html=True,
    )
    st.caption(
        f"Robust score (unitless), shared scale {minimum:g} to {maximum:g}. "
        f"Dashed marker: threshold > {ANOMALY_THRESHOLD}. Contribution uses the detector output."
    )


def render_incident_center(data: Dict, scenario: str, mode: str = DEFAULT_THEME) -> None:
    """Flagged-date table plus an explainable investigation from real output."""
    assessments: List[Dict] = data.get("assessments", [])
    table = flagged_frame(assessments)
    if table.empty:
        st.info(
            "No flagged dates in this scenario. Normal reporting produces no "
            "regional alert and no isolated anomaly."
        )
        return

    with st.container(key="mu_incident_select"):
        date_col, filter_col = st.columns([1.6, 1])
        with filter_col:
            filter_label = st.selectbox(
                "Filter by status",
                ["All flagged dates", "Review required", "Unconfirmed", "Isolated anomaly"],
            )
        filtered = table if filter_label == "All flagged dates" else table[table["Status"] == filter_label]
        if filtered.empty:
            st.info("No flagged date matches this filter.")
            return
        labels = dict(zip(filtered["Date"], filtered["Status"]))
        with date_col:
            selected_date = select_shared_date(
                list(labels), "Inspect flagged date",
                default=default_inspection_date(assessments),
                format_func=lambda value: f"{value} · {labels[value]}",
            )
    investigation = incident_investigation(data, selected_date)
    if investigation is None:
        return

    query = build_evidence_query(investigation["assessment"], scenario=scenario)
    label, tone = human_status(investigation["status"])
    names = ", ".join(investigation["supporting_names"]) or "None"
    quorum = "Met" if investigation["quorum_met"] else "Not met"
    persistence = "Met" if investigation["persistence_met"] else "Not met"
    persistence_dates = ", ".join(investigation["persistence_dates"]) or "None"
    supporting = len(investigation["supporting_hospitals"])
    with st.container(key="mu_incident_body"):
        decision, observations = st.columns([1, 1.35])
        with decision, st.container(key="mu_decision_panel"):
            st.markdown(
                f'<div class="mu-verdict {tone}"><p class="mu-eyebrow">Selected assessment / {selected_date}</p>'
                f'<h2>{label} · {html.escape(names)}</h2>'
                f'<p>{html.escape(investigation["explanation"])}</p><code>{query.incident_id}</code></div>',
                unsafe_allow_html=True,
            )
            render_sequence([
                ("Local anomalies", f"{supporting} flagged sites", f"{names} · score > {ANOMALY_THRESHOLD}"),
                ("Regional corroboration", quorum, f'{supporting} of {investigation["quorum_required"]} required sites on the same day'),
                ("Persistence", persistence, f'{len(investigation["persistence_dates"])} of {investigation["persistence_required"]} required days in {investigation["persistence_window"]} calendar days · {persistence_dates}'),
                ("Human review", label, "A human assesses the signal. No outbreak is confirmed."),
            ])
        with observations, st.container(key="mu_observations_panel"):
            panel_heading("Hospital anomaly evidence", "hospital", "Respiratory cases and unitless detector scores")
            render_score_comparison(investigation["hospitals"])
            if st.button("Continue to Evidence & Audit", key="incident_to_evidence", type="primary", width="stretch"):
                request_navigation("Evidence & Audit", selected_date)
            if st.button("Continue to Response Coordination", key="incident_to_response", width="stretch"):
                request_navigation("Response Coordination", selected_date)

    if investigation["hospitals"]:
        detector_rows = []
        for hospital in investigation["hospitals"]:
            detector_rows.append(
                {
                    "Hospital": (
                        f'{hospital["city"]} · {hospital["hospital_id"]}'
                    ),
                    "Observed": (
                        hospital["observed_cases"]
                        if hospital["observed_cases"] is not None
                        else "n/a"
                    ),
                    "Baseline median": _format_number(
                        hospital["baseline_median"], 1
                    ),
                    "MAD": _format_number(hospital["mad"], 1),
                    "Robust score": _format_number(
                        hospital["anomaly_score"], 2
                    ),
                    "Threshold": f'> {hospital["threshold"]}',
                    "Score > threshold": (
                        "Yes" if hospital["exceeded_threshold"] else "No"
                    ),
                    "Role": (
                        "Contributing"
                        if hospital["contributing"]
                        else "Not contributing"
                    ),
                }
            )
        with st.expander("Hospital observations, baselines and thresholds"):
            render_grid(pd.DataFrame(detector_rows), mode)
            st.caption(f'{investigation["indicator"]} · {selected_date} · unavailable values shown as n/a.')
    else:
        st.info(
            "Per-hospital detector output is unavailable for this date. No score "
            "is invented."
        )

    warnings = investigation["data_quality_warnings"]
    if warnings:
        st.markdown(
            '<div class="mu-note amber"><strong>Data-quality notes.</strong> '
            + " ".join(html.escape(w) for w in warnings)
            + "</div>",
            unsafe_allow_html=True,
        )
    with st.expander("Assessment index and deterministic checks"):
        passed = _format_check_groups(investigation["checks_passed"])
        failed = _format_check_groups(investigation["checks_failed"])
        st.caption(f'Window starts {investigation["persistence_window_start"]} · Passed: {passed} · Failed: {failed}')
        render_grid(table.rename(columns={"Evidence days": "Supporting dates"}), mode)


def evidence_fields_markup(fields: Mapping, keys: Tuple[str, ...]) -> str:
    items = []
    for key in keys:
        value = fields.get(key, "")
        if key in ("explorer_url", "mirror_node_url") and value.lower().startswith(("http://", "https://")):
            title = "Open explorer" if key == "explorer_url" else "Open public Mirror Node record"
            body = f'<a href="{html.escape(value, quote=True)}" target="_blank" rel="noopener noreferrer">{title}</a>'
        else:
            body = html.escape(value) or "Not supplied"
        items.append(f'<div><dt>{EVIDENCE_FIELD_LABELS[key]}</dt><dd>{body}</dd></div>')
    return f'<dl class="mu-ledger-fields">{"".join(items)}</dl>'


def render_evidence_audit(data: Dict, scenario: str) -> None:
    """Render exact-query provider evidence with explicit, honest states."""
    assessments = [
        item
        for item in data.get("assessments", [])
        if isinstance(item, Mapping) and item.get("date")
    ]
    if not assessments:
        st.info("No assessment is available for exact-query evidence review.")
        return

    dates = [str(item["date"]) for item in assessments]
    selected_date = select_shared_date(
        dates,
        "Assessment date for evidence review",
        default=default_inspection_date(assessments),
    )
    selected = next(item for item in assessments if str(item["date"]) == selected_date)
    query = build_evidence_query(selected, scenario=scenario)
    with st.container(key="mu_ledger"):
        verification, identity = st.columns([1.12, 1])
        with verification, st.container(key="mu_proof_actions"):
            verdict = st.empty()
            detail = st.empty()
            verify_slot = st.empty()
            refresh = st.button("Refresh evidence lookup")
            raw = hedera_evidence_for_assessment(selected, scenario, refresh=refresh)
            provider = _evidence_provider
            if isinstance(provider, ReadOnlyHederaEvidenceProvider) and provider.can_reverify(query, raw):
                if verify_slot.button("Verify with Hedera Mirror Node (read-only)", type="primary", width="stretch"):
                    raw = provider.reverify(query)
            evidence = normalize_evidence(raw, query)
            state = evidence["state"] if evidence is not None else "missing"
            meta = EVIDENCE_STATE_META[state]
            verdict.markdown(
                f'<div class="mu-verdict mu-proof {meta["tone"]}">{icon("shield")}'
                '<p class="mu-eyebrow">Integrity verdict</p>'
                f'<h2>{html.escape(meta["label"])}</h2><p>{html.escape(meta["detail"])}</p></div>',
                unsafe_allow_html=True,
            )
            note = evidence["note"] if evidence else (
                "No exact provider record for this assessment. Publication status cannot be established here."
            )
            if note:
                detail.caption(note)
            provenance = evidence["provenance"] if evidence else None
            if provenance in PROVENANCE_NOTES:
                st.caption(f"Provenance: {PROVENANCE_NOTES[provenance]}")
            if evidence and evidence["is_verified"]:
                freshness = evidence["verified_at"] or "not supplied · captured verification only"
                st.caption(f"Verification freshness: {freshness}")

        with identity, st.container(key="mu_identity_panel"):
            panel_heading("Canonical identity", "shield")
            label, _ = human_status(selected["status"])
            names = ", ".join(HOSPITALS.get(hid, hid) for hid in selected["supporting_hospitals"])
            st.markdown(
                f'<p class="mu-site-context">{html.escape(label)} · {html.escape(names or "No supporting sites")}</p>'
                f'{evidence_fields_markup(query.to_dict(), ("assessment_date", "scenario"))}', unsafe_allow_html=True,
            )
            st.caption("Incident ID")
            st.code(query.incident_id, language=None, wrap_lines=True)
            st.caption("Canonical payload hash · SHA-256")
            st.code(query.payload_hash, language=None, wrap_lines=True)

    fields = evidence["fields"] if evidence else {}
    proof_fields = ("topic_id", "sequence_number", "transaction_id", "consensus_timestamp", "explorer_url", "mirror_node_url")
    with st.container(key="mu_proof_body"):
        commitment, pathway = st.columns([1, 1.12])
        with commitment, st.container(key="mu_commitment_panel"):
            panel_heading("HCS commitment", "network", "Public network coordinates, when supplied")
            st.markdown(evidence_fields_markup(fields, proof_fields), unsafe_allow_html=True)
        with pathway, st.container(key="mu_proof_path"):
            panel_heading("Verification pathway", "pulse")
            render_sequence([
                ("Assessment", "Exact identity", "Date, scenario and incident ID select the assessment."),
                ("Canonical hash", "Payload fingerprint", "The canonical assessment bytes determine the SHA-256 digest."),
                ("HCS commitment", "Consensus record", "Topic, sequence and transaction identify the public commitment."),
                ("Independent check", meta["label"], "Mirror Node verification checks integrity, not clinical status."),
            ])
    with st.expander("Technical metadata"):
        st.markdown(
            evidence_fields_markup(fields, tuple(key for key in EVIDENCE_PUBLIC_FIELDS if key not in proof_fields)),
            unsafe_allow_html=True,
        )
        for key in ("topic_id", "transaction_id", "sequence_number", "consensus_timestamp"):
            if key in fields:
                st.caption(EVIDENCE_FIELD_LABELS[key])
                st.code(fields[key], language=None, wrap_lines=True)
    st.caption(
        f"Contract {EVIDENCE_CONTRACT_STATUS}. Verification is independent "
        "and read-only."
    )
    if st.button("Continue to Response Coordination", key="evidence_to_response"):
        request_navigation("Response Coordination", selected_date)


def render_response_coordination(data: Dict, scenario: str) -> None:
    """Human workflow explanation with explicitly simulated controls."""
    assessments = [
        item
        for item in data.get("assessments", [])
        if isinstance(item, Mapping) and item.get("date")
    ]
    investigation = None
    selected_date = None
    if assessments:
        dates = [str(item["date"]) for item in assessments]
        selected_date = resolve_selected_date(
            dates,
            st.session_state.get("mu_selected_date"),
            default_inspection_date(assessments),
        )
        if selected_date:
            investigation = incident_investigation(data, selected_date)

    with st.container(key="mu_response_body"):
        briefing, controls = st.columns([1, 1.12])
        if investigation is not None:
            with briefing, st.container(key="mu_briefing_panel"):
                panel_heading("Consultation brief", "network", "Simulation only")
                label, tone = human_status(investigation["status"])
                names = ", ".join(investigation["supporting_names"]) or "None"
                query = build_evidence_query(investigation["assessment"], scenario=scenario)
                st.markdown(
                    f'<div class="mu-verdict {tone}"><p class="mu-eyebrow">Selected assessment</p>'
                    f'<h2>{label} · {html.escape(names)}</h2><p><time>{selected_date}</time></p>'
                    f'<code>{html.escape(query.incident_id)}</code>'
                    f'<p>{html.escape(investigation["explanation"])}</p></div>',
                    unsafe_allow_html=True,
                )
                if st.button("Back to Evidence & Audit", key="response_to_evidence"):
                    request_navigation("Evidence & Audit", selected_date)
        else:
            briefing.info("No flagged assessment is available in this scenario.")

        with controls, st.container(key="mu_consultation"):
            panel_heading("Simulated acknowledgements", "shield", "No operational or clinical action")
            local = st.checkbox("Simulated local acknowledgement", value=False)
            network = st.checkbox("Simulated cross-hospital acknowledgement", value=False)
            state = response_simulation_state(local, network)
            st.markdown(
                f'<div class="mu-verdict info"><p class="mu-eyebrow">Simulation state</p><h2>{state}</h2>'
                "<p>No authorization, clinical instruction, dispatch, resource transfer or on-chain record.</p></div>",
                unsafe_allow_html=True,
            )
    with st.container(key="mu_response_path"):
        panel_heading("Human consultation pathway", "pulse")
        render_sequence([
            ("Local validation", "Acknowledged in demo" if local else "Awaiting acknowledgement",
             "Review the local counts and reporting context."),
            ("Network review", "Acknowledged in demo" if network else "Awaiting acknowledgement",
             "Compare same-day signals and persistence."),
            ("Decision boundary", "Human authorization only", "The demonstration does not authorize or initiate a response."),
        ])


def main() -> None:
    """Streamlit entry point."""
    page_icon = str(FAVICON) if FAVICON.is_file() else None
    st.set_page_config(
        page_title="MONITUS | Command Center",
        page_icon=page_icon,
        layout="wide",
        initial_sidebar_state="auto",
    )
    apply_pending_navigation()
    ensure_default_evidence_provider(st.session_state)

    section = render_sidebar()
    scenario, mode, data, summary = render_workspace(section)
    st.html(stylesheet(mode))
    if st.session_state.get("mu_last_scenario") != scenario:
        st.session_state["mu_last_scenario"] = scenario
        # A new scenario must never inherit a stale incident date.
        st.session_state["mu_selected_date"] = None

    if st.session_state.get("mu_historical_replay"):
        st.caption(
            "Historical public aggregate data (NYC DOHMH) · Residential geographical areas "
            "(mod_zcta), not hospitals · Separate from synthetic scenarios and Hedera evidence."
        )
        if st.button("Return to synthetic command center", key="mu_close_historical_replay"):
            st.session_state["mu_historical_replay"] = False
            st.rerun()
        render_historical_replay()
        return

    if not data.get("available"):
        st.warning(
            "Synthetic scenario data is not available. Expected file: "
            f"{data.get('csv_path', 'unknown')}"
        )
        return

    if section == "Overview":
        render_overview(data, summary, mode)
    elif section == "Hospital Network":
        render_hospital_network(data, mode)
    elif section == "Incident Center":
        render_incident_center(data, scenario, mode)
    elif section == "Evidence & Audit":
        render_evidence_audit(data, scenario)
    elif section == "Response Coordination":
        render_response_coordination(data, scenario)


if __name__ == "__main__":
    main()
