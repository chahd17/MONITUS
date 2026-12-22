#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Standalone Streamlit component for MONITUS historical replay.

This module is independently importable by CHAHD. It does not modify the
existing MONITUS dashboard, theme, or detection logic.

Usage (from CHAHD's dashboard):
    from demo.historical_replay import render_historical_replay
    render_historical_replay()

The component loads a prepared local dataset and runs the historical replay
offline (no NYC API call, no credentials, no blockchain writes).
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Dict, List, Optional

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from ai_service.historical_replay import (  # noqa: E402
    DEFAULT_DATASET_PATH,
    DEFAULT_MANIFEST_PATH,
    ReplayConfig,
    load_and_run,
)

STATUS_LABELS = {
    "REGIONAL_SIGNAL_REQUIRES_REVIEW": "Review required (multi-area, persistent)",
    "REGIONAL_SIGNAL_UNCONFIRMED": "Unconfirmed (multi-area, persistence not met)",
    "ISOLATED_ANOMALY": "Isolated anomaly (single area)",
    "NORMAL": "Normal",
}


@st.cache_data(show_spinner=False)
def load_historical_replay(dataset_path: str = str(DEFAULT_DATASET_PATH)) -> Dict:
    """Load prepared data and run the deterministic historical replay (cached)."""
    return load_and_run(dataset_path=Path(dataset_path), manifest_path=DEFAULT_MANIFEST_PATH, config=ReplayConfig())


def _area_options(individual_results: Dict[str, List[Dict]]) -> List[Tuple[str, str]]:
    options = []
    for area_id in sorted(individual_results.keys()):
        rows = individual_results[area_id]
        label = rows[0].get("area_label", area_id) if rows else area_id
        options.append((area_id, label))
    return options


def _status_for_date(assessments: List[Dict], date_str: str) -> Optional[Dict]:
    for a in assessments:
        if a.get("date") == date_str:
            return a
    return None


def _build_area_frame(rows: List[Dict]) -> pd.DataFrame:
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame(rows)
    # Friendly columns for display
    keep = [
        "date", "mod_zcta", "borough", "observed_rate_percent", "baseline_median",
        "mad", "anomaly_score", "anomaly_flag", "observed_cases_raw_ili_pne",
        "total_ed_visits", "ili_pne_admissions",
    ]
    cols = [c for c in keep if c in df.columns]
    return df[cols].copy()


def _timeseries_figure(area_label: str, rows: List[Dict], selected_date: Optional[str]) -> go.Figure:
    df = pd.DataFrame(rows)
    fig = go.Figure()
    if df.empty:
        fig.update_layout(title=f"{area_label} — no valid observations", height=420)
        return fig
    fig.add_trace(go.Scatter(
        x=df["date"], y=df["observed_rate_percent"], mode="lines+markers",
        name="Observed ILI/pne per 100 ED visits", line=dict(color="#2E6FD8", width=2), marker=dict(size=4),
    ))
    fig.add_trace(go.Scatter(
        x=df["date"], y=df["baseline_median"], mode="lines",
        name="Baseline median (previous 21 observations)", line=dict(color="#7A7A7A", width=2, dash="dash"),
    ))
    # Highlight anomalies
    anom = df[df["anomaly_flag"] == True]  # noqa: E712
    if not anom.empty:
        fig.add_trace(go.Scatter(
            x=anom["date"], y=anom["observed_rate_percent"], mode="markers",
            name="Statistical signal requiring review (score > 3.5)", marker=dict(color="#D64545", size=9, symbol="diamond"),
        ))
    if selected_date and selected_date in set(df["date"]):
        fig.add_vline(x=selected_date, line_width=2, line_dash="dot", line_color="#444444")
    fig.update_layout(
        title=f"{area_label} — ILI/pneumonia ED visit rate",
        xaxis_title="Date",
        yaxis_title="ILI/pne visits per 100 ED visits (normalized visit proportion)",
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0),
        height=420,
        margin=dict(l=40, r=20, t=60, b=40),
    )
    return fig


def _regional_figure(assessments: List[Dict], selected_date: Optional[str]) -> go.Figure:
    if not assessments:
        return go.Figure()
    df = pd.DataFrame(assessments)
    # numeric code for status
    status_order = ["NORMAL", "ISOLATED_ANOMALY", "REGIONAL_SIGNAL_UNCONFIRMED", "REGIONAL_SIGNAL_REQUIRES_REVIEW"]
    status_to_y = {s: i for i, s in enumerate(status_order)}
    df["status_y"] = df["status"].map(status_to_y).fillna(0)
    colors = {
        "NORMAL": "#8FBF8F",
        "ISOLATED_ANOMALY": "#E6B35A",
        "REGIONAL_SIGNAL_UNCONFIRMED": "#F28E5C",
        "REGIONAL_SIGNAL_REQUIRES_REVIEW": "#D64545",
    }
    fig = go.Figure()
    for status in status_order:
        sub = df[df["status"] == status]
        if sub.empty:
            continue
        fig.add_trace(go.Scatter(
            x=sub["date"], y=sub["status_y"], mode="markers",
            name=STATUS_LABELS.get(status, status),
            marker=dict(color=colors.get(status, "#888"), size=10, symbol="square"),
            customdata=sub[["num_supporting_sites", "supporting_hospitals"]].values,
            hovertemplate="Date: %{x}<br>Status: " + STATUS_LABELS.get(status, status) + "<br>Supporting residential areas: %{customdata[0]}<extra></extra>",
        ))
    if selected_date and selected_date in set(df["date"]):
        fig.add_vline(x=selected_date, line_width=2, line_dash="dot", line_color="#444444")
    fig.update_layout(
        title="Regional corroboration / verification status by date",
        xaxis_title="Date",
        yaxis=dict(
            title="Status",
            tickmode="array",
            tickvals=list(status_to_y.values()),
            ticktext=["Normal", "Isolated", "Unconfirmed regional", "Review required"],
        ),
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0),
        height=360,
        margin=dict(l=40, r=20, t=60, b=40),
    )
    return fig


def _replay_explanation(text: str) -> str:
    """Map shared-engine wording to historical replay geographical terminology."""
    if not text:
        return text
    replacements = (
        ("Individual-hospital", "Individual-area"),
        ("hospitals", "residential areas"),
        ("hospital", "residential area"),
    )
    result = str(text)
    for old, new in replacements:
        result = result.replace(old, new)
    return result


def _render_source_and_limitations(manifest: Optional[Dict], summary: Dict) -> None:
    with st.expander("Data source, provenance, and scientific limitations", expanded=False):
        if manifest:
            ds = manifest.get("dataset", {})
            sel = manifest.get("selection", {})
            integ = manifest.get("integrity", {})
            st.markdown(
                f"""
**Official source (NYC Open Data / DOHMH)**
- Dataset: {ds.get('name', 'n/a')}
- Dataset ID: `{ds.get('id', 'n/a')}`
- Agency: {ds.get('agency', 'n/a')}
- API: {ds.get('api_url', 'n/a')}
- Metadata: {ds.get('metadata_url', 'n/a')}
- Notes: {ds.get('notes', '')}

**Selection / snapshot policy**
- Extract snapshot: `{sel.get('extract_date', 'n/a')}` (latest available snapshot; single snapshot prevents cross-snapshot duplicate counting)
- Observation period: `{sel.get('date_start', 'n/a')}` to `{sel.get('date_end', 'n/a')}`
- Selected residential areas (mod_zcta): `{', '.join(sel.get('selected_mod_zctas', []))}`
- Policy: {sel.get('snapshot_policy', 'n/a')}
- As-of note: {sel.get('as_of_note', 'n/a')}

**Integrity (SHA-256)**
- Prepared CSV: `{integ.get('prepared_csv_sha256', 'n/a')}`
- Raw JSON: `{integ.get('raw_sha256', 'n/a')}`
- Manifest: `{integ.get('manifest_sha256', 'n/a')}`
"""
            )
        st.markdown(
            """
**Scientific limitations (important)**
- Retrospective historical replay using the **fixed 2022-12-05 extraction snapshot**, not historically available real-time prediction.
- `mod_zcta` identifies **residential geographical areas, never hospitals** and not individuals.
- Indicator = **ILI/pneumonia visits per 100 emergency department visits** (normalized visit proportion, **not population incidence**).
- A flagged anomaly is a **statistical signal requiring review**, not a confirmed outbreak and not clinical validation.
- Eight-area selection (high-volume ZCTAs with complete coverage in the window; 10029, 10456, 10457, 10467, 11207, 11212, 11226, 11368) is **not representative of NYC** and may be affected by selection bias.
- Observation-date baseline prevents future-observation leakage; extraction-snapshot availability is separate and does not prove as-of real-time availability.
- No sensitivity/specificity/accuracy/F1 is claimed because there are no ground-truth outbreak labels in this dataset.
- Existing MONITUS ML/federated models are not retrained; this replay reuses the unchanged statistical detection/corroboration/verification logic through an independent adapter.
- Historical replay outputs are **not** blockchain-verified and are not linked to synthetic Hedera proofs.
"""
        )
        if summary.get("data_quality_issue_count", 0) > 0:
            st.warning(f"Data quality issues recorded: {summary['data_quality_issue_count']}. See details below.")
            st.dataframe(pd.DataFrame(summary.get("data_quality_issues", [])), use_container_width=True)
        else:
            st.success("Data quality check: no missing/invalid/duplicate observation issues were recorded for the prepared dataset.")


def render_historical_replay(dataset_path: Optional[str] = None) -> None:
    """Render the standalone historical replay section.

    Parameters
    ----------
    dataset_path:
        Optional path to a prepared CSV. Defaults to the repository's prepared
        NYC ED ILI/pneumonia dataset.
    """
    st.subheader("Historical Replay — Real Public Health Data (NYC)")
    st.caption(
        "Retrospective historical replay using fixed 2022-12-05 extraction snapshot on genuine NYC DOHMH "
        "emergency-department surveillance observations. Residential geographical areas (never hospitals). "
        "ILI/pneumonia visits per 100 ED visits (not population incidence). Statistical signals requiring review, "
        "not confirmed outbreaks. No blockchain writes."
    )

    path = dataset_path or str(DEFAULT_DATASET_PATH)
    try:
        result = load_historical_replay(path)
    except Exception as exc:
        st.error(f"Historical replay data could not be loaded: {exc}")
        st.info("The prepared dataset is required for offline demo. Run scripts/prepare_nyc_ed_ili.py --download to regenerate it (network required).")
        return

    manifest = result.get("manifest")
    replay = result["replay"]
    summary = result["summary"]
    individual = replay["individual_results"]
    assessments = replay["assessments"]

    # Guard against datasets with no usable observations (e.g. invalid denominators).
    if summary.get("areas_analyzed", 0) == 0 or summary.get("total_area_days_analyzed", 0) == 0:
        st.error("No valid observations were available for historical replay (no imputation applied).")
        if summary.get("data_quality_issue_count", 0) > 0:
            st.dataframe(pd.DataFrame(summary.get("data_quality_issues", [])), use_container_width=True)
        _render_source_and_limitations(manifest, summary)
        return

    # Overview metrics
    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric("Areas analyzed", summary["areas_analyzed"])
    c2.metric("Area-days analyzed", summary["total_area_days_analyzed"])
    c3.metric("Anomaly area-days", summary["anomaly_area_day_count"])
    c4.metric("Regional signal days", summary["regional_signal_day_count"])
    c5.metric("Review-required days", summary["review_required_day_count"])

    sel = (manifest or {}).get("selection", {})
    ds = (manifest or {}).get("dataset", {})
    st.markdown(
        f"**Source:** {ds.get('name', 'NYC DOHMH dataset')} (`{ds.get('id', '2nwg-uqyg')}`) — "
        f"extract snapshot `{sel.get('extract_date', 'n/a')}`. "
        f"**Observed dates:** {sel.get('date_start', 'n/a')} to {sel.get('date_end', 'n/a')} | "
        f"**Indicator:** ILI/pneumonia visits per 100 ED visits (normalized visit proportion, not population incidence). "
    )

    # Selection controls
    area_options = _area_options(individual)
    labels = {aid: label for aid, label in area_options}
    area_ids = [aid for aid, _ in area_options]
    default_area = "ZCTA_11226" if "ZCTA_11226" in area_ids else (area_ids[0] if area_ids else None)

    left, right = st.columns([2, 1])
    with left:
        selected_area = st.selectbox(
            "Residential geographical area (mod_zcta; not a hospital)",
            options=area_ids,
            format_func=lambda aid: labels.get(aid, aid),
            index=area_ids.index(default_area) if default_area in area_ids else 0,
            key="hist_replay_area",
        )
    # Dates from selected area
    area_rows = individual.get(selected_area, [])
    available_dates = [r["date"] for r in area_rows]
    # default date: a review-required date if present, else last anomaly, else last date
    review_dates = [a["date"] for a in assessments if a.get("status") == "REGIONAL_SIGNAL_REQUIRES_REVIEW"]
    default_date = None
    for candidate in (review_dates[-1:] + [available_dates[-1] if available_dates else None]):
        if candidate and candidate in available_dates:
            default_date = candidate
            break
    if default_date is None and available_dates:
        default_date = available_dates[-1]
    with right:
        selected_date = st.selectbox(
            "Observation date",
            options=available_dates,
            index=available_dates.index(default_date) if default_date in available_dates else max(0, len(available_dates) - 1),
            key="hist_replay_date",
        )

    # Assessment for selected date
    assessment = _status_for_date(assessments, selected_date)
    if assessment:
        status = assessment.get("status", "NORMAL")
        st.info(
            f"**{selected_date} — {STATUS_LABELS.get(status, status)}**. "
            f"Supporting residential areas: {assessment.get('num_supporting_sites', 0)}. {_replay_explanation(assessment.get('explanation', ''))}"
        )

    # Charts
    chart_left, chart_right = st.columns(2)
    with chart_left:
        st.plotly_chart(_timeseries_figure(labels.get(selected_area, selected_area), area_rows, selected_date), use_container_width=True)
    with chart_right:
        st.plotly_chart(_regional_figure(assessments, selected_date), use_container_width=True)

    # Selected area/day details
    st.markdown("#### Selected area — computed indicators")
    selected_row = next((r for r in area_rows if r["date"] == selected_date), None)
    if selected_row:
        d1, d2, d3, d4, d5 = st.columns(5)
        d1.metric("Observed ILI/pne per 100 ED", f"{selected_row.get('observed_rate_percent', 0):.2f}")
        d2.metric("Baseline median per 100 ED", f"{selected_row.get('baseline_median', 0):.2f}")
        d3.metric("MAD", f"{selected_row.get('mad', 0):.2f}")
        d4.metric("Anomaly score", f"{selected_row.get('anomaly_score', 0):.2f}")
        d5.metric("Flagged", "Yes" if selected_row.get("anomaly_flag") else "No")
        st.caption(
            f"Raw counts (genuine): ILI/pne visits = {selected_row.get('observed_cases_raw_ili_pne')}, "
            f"total ED visits = {selected_row.get('total_ed_visits')}, "
            f"ILI/pne admissions = {selected_row.get('ili_pne_admissions')}. "
            f"Normalized proportion = ILI/pne visits / total ED visits * 100 (not population incidence)."
        )

    # Explainable representative signals
    st.markdown("#### Representative detected signals (actual computed results)")
    rep = summary.get("representative_signals", [])
    if not rep:
        st.write("No anomaly signals were detected for the selected period/areas with the current parameters.")
    else:
        for sig in rep:
            title = f"{sig['date']} — {STATUS_LABELS.get(sig['status'], sig['status'])} ({sig['num_supporting_areas']} residential area(s))"
            with st.expander(title, expanded=(sig["date"] == selected_date)):
                st.write(_replay_explanation(sig.get("explanation", "")))
                st.write(f"Evidence dates: {', '.join(sig.get('evidence_dates', [])) or 'n/a'}")
                st.write(f"Checks passed: {', '.join(sig.get('checks_passed', [])) or 'none'}; Checks failed: {', '.join(sig.get('checks_failed', [])) or 'none'}")
                details = sig.get("area_details", [])
                if details:
                    st.dataframe(pd.DataFrame(details), use_container_width=True)

    # Per-area summary
    st.markdown("#### Per-area summary")
    per_area = summary.get("per_area", {})
    if per_area:
        rows = []
        for aid, info in per_area.items():
            rows.append({
                "area_id": aid,
                "area_label": info.get("area_label", aid),
                "observations_analyzed": info.get("observations_analyzed"),
                "anomaly_days": info.get("anomaly_days"),
                "max_anomaly_score": info.get("max_score"),
            })
        st.dataframe(pd.DataFrame(rows).sort_values(["anomaly_days", "max_anomaly_score"], ascending=False), use_container_width=True)

    # Area time series table (compact)
    with st.expander("Selected area observations (computed)", expanded=False):
        frame = _build_area_frame(area_rows)
        if not frame.empty:
            st.dataframe(frame, use_container_width=True)

    _render_source_and_limitations(manifest, summary)

    st.caption(
        "Methods reused without modification: AnomalyDetector (median/MAD, 21 previous observations), "
        "RegionalDetector (>=2 residential areas same date), AlertVerifier (persistence 2 of 3 calendar days). "
        "Adaptation: ILI/pneumonia visits per 100 ED visits; residential ZCTA areas (never hospitals). "
        "No ML/Federated retraining. No blockchain linkage."
    )


# Convenience alias for explicit imports
__all__ = ["render_historical_replay", "load_historical_replay"]
