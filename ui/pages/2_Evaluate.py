"""Evaluation dashboard — ui/pages/2_Evaluate.py

Lets developers run, inspect, and manage the test suite against the
live Code Assistant API. Accessible as the second page in the Streamlit app.
"""
from __future__ import annotations

import json
import os
import sys
import time
import uuid
from pathlib import Path

import pandas as pd
import requests
import streamlit as st

# Allow importing eval.runner from the project root
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from eval.runner import EvalRunner, EvalSummary, TestCase, TestResult, load_test_cases, save_test_cases

# ── Config ────────────────────────────────────────────────────────
API_BASE        = os.getenv("API_BASE", "http://localhost:8000").rstrip("/")
TEST_CASES_PATH = ROOT / "eval" / "test_cases.json"

st.set_page_config(page_title="Evaluate — Code Assistant", page_icon="🧪", layout="wide")

# ── Session state ─────────────────────────────────────────────────
if "test_cases"     not in st.session_state:
    try:
        st.session_state.test_cases = load_test_cases(TEST_CASES_PATH)
    except Exception:
        st.session_state.test_cases = []

if "results"        not in st.session_state:
    st.session_state.results  = []
if "summary"        not in st.session_state:
    st.session_state.summary  = None
if "running"        not in st.session_state:
    st.session_state.running  = False


# ── Helpers ───────────────────────────────────────────────────────
STATUS_ICON = {"pass": "✅", "partial": "🟡", "fail": "❌", "error": "💥"}
STATUS_COLOR = {"pass": "green", "partial": "orange", "fail": "red", "error": "gray"}

def metric_card(label: str, value: str, delta: str = "", color: str = "normal"):
    st.metric(label=label, value=value, delta=delta if delta else None)

def results_to_df(results: list[TestResult]) -> pd.DataFrame:
    rows = []
    for r in results:
        rows.append({
            "Status":       STATUS_ICON.get(r.status, "?") + " " + r.status,
            "Test":         r.test_name,
            "Repo":         r.repo or "all",
            "Retrieval":    "✅" if r.retrieval_hit  else "❌",
            "Rank":         r.retrieval_rank if r.retrieval_rank else "—",
            "Answer":       "✅" if r.answer_pass else "❌",
            "Matched KW":   ", ".join(r.matched_keywords) or "—",
            "Missing KW":   ", ".join(r.missing_keywords) or "—",
            "Latency (ms)": r.latency_ms,
            "Error":        r.error or "—",
        })
    return pd.DataFrame(rows)

def check_server() -> bool:
    try:
        return requests.get(f"{API_BASE}/health/live", timeout=3).ok
    except Exception:
        return False

# ── Sidebar ───────────────────────────────────────────────────────
with st.sidebar:
    st.markdown("## 🧪 Evaluation")
    st.caption(f"Backend: `{API_BASE}`")

    online = check_server()
    if online:
        st.success("Server online", icon="🟢")
    else:
        st.error("Server offline", icon="🔴")

    st.divider()
    st.markdown(f"**{len(st.session_state.test_cases)}** test cases loaded")
    st.caption(str(TEST_CASES_PATH.relative_to(ROOT)))

    st.divider()

    # Run button
    run_disabled = not online or st.session_state.running
    if st.button("▶  Run All Tests", type="primary", use_container_width=True, disabled=run_disabled):
        st.session_state.running = True
        st.rerun()

    # Run single selected test
    tc_names = [f"[{tc.id}] {tc.name}" for tc in st.session_state.test_cases]
    selected_label = st.selectbox("Run single test", ["— select —"] + tc_names)
    if st.button("▶  Run Selected", use_container_width=True, disabled=run_disabled or selected_label == "— select —"):
        idx = tc_names.index(selected_label)
        tc  = st.session_state.test_cases[idx]
        with st.spinner(f"Running: {tc.name}"):
            runner = EvalRunner(api_base=API_BASE)
            result = runner.run_one(tc)
        # Upsert into results
        existing_ids = [r.test_id for r in st.session_state.results]
        if result.test_id in existing_ids:
            i = existing_ids.index(result.test_id)
            st.session_state.results[i] = result
        else:
            st.session_state.results.append(result)
        st.rerun()

    st.divider()

    # Clear results
    if st.button("🗑  Clear Results", use_container_width=True):
        st.session_state.results = []
        st.session_state.summary = None
        st.rerun()

    # Download results
    if st.session_state.results:
        df = results_to_df(st.session_state.results)
        csv = df.to_csv(index=False)
        st.download_button(
            "⬇  Download CSV",
            data=csv,
            file_name=f"eval_results_{int(time.time())}.csv",
            mime="text/csv",
            use_container_width=True,
        )


# ── Run all — live execution block ────────────────────────────────
if st.session_state.running:
    st.markdown("## Running evaluation suite…")
    progress_bar  = st.progress(0.0)
    status_text   = st.empty()
    live_results  = []

    runner = EvalRunner(api_base=API_BASE)

    for i, tc in enumerate(st.session_state.test_cases):
        status_text.markdown(f"**[{i+1}/{len(st.session_state.test_cases)}]** Running: `{tc.name}`")
        result = runner.run_one(tc)
        live_results.append(result)
        progress_bar.progress((i + 1) / len(st.session_state.test_cases))

    summary = EvalRunner._summarise(live_results)

    st.session_state.results = live_results
    st.session_state.summary = summary
    st.session_state.running = False
    status_text.markdown("**Done!**")
    st.rerun()


# ── Main content ──────────────────────────────────────────────────
st.markdown("# 🧪 Evaluation Dashboard")
st.caption("Test retrieval quality, answer correctness, and latency across your indexed repos.")

tabs = st.tabs(["📊 Results", "📋 Test Cases", "➕ Add Test Case"])


# ── Tab 1: Results ────────────────────────────────────────────────
with tabs[0]:
    if not st.session_state.results:
        st.info("No results yet. Click **Run All Tests** in the sidebar to start.", icon="ℹ️")
    else:
        summary = st.session_state.summary
        results = st.session_state.results

        # ── Summary metrics ──────────────────────────────────────
        if summary:
            st.markdown("### Summary")
            c1, c2, c3, c4, c5, c6 = st.columns(6)
            with c1:
                st.metric("Total",   summary.total)
            with c2:
                st.metric("✅ Pass",   summary.passed,
                          delta=f"{summary.passed/summary.total*100:.0f}%" if summary.total else None)
            with c3:
                st.metric("🟡 Partial", summary.partial)
            with c4:
                st.metric("❌ Fail",   summary.failed)
            with c5:
                st.metric("Hit Rate",  f"{summary.hit_rate*100:.1f}%",
                          help="% of tests where the expected file appeared in retrieved sources")
            with c6:
                st.metric("Ans. Pass", f"{summary.answer_pass_rate*100:.1f}%",
                          help="% of tests where all expected keywords appeared in the answer")

            c7, c8, c9 = st.columns(3)
            with c7:
                st.metric("MRR",         f"{summary.mrr:.3f}",
                          help="Mean Reciprocal Rank — higher is better (max 1.0)")
            with c8:
                st.metric("Avg Latency", f"{summary.avg_latency_ms:.0f} ms")
            with c9:
                st.metric("P95 Latency", f"{summary.p95_latency_ms:.0f} ms")

            st.divider()

        # ── Results table ────────────────────────────────────────
        st.markdown("### Per-test Results")

        df = results_to_df(results)
        st.dataframe(
            df,
            use_container_width=True,
            column_config={
                "Latency (ms)": st.column_config.NumberColumn(format="%.0f ms"),
            },
            hide_index=True,
        )

        st.divider()

        # ── Drill-down ───────────────────────────────────────────
        st.markdown("### Drill Down")
        result_labels = [f"{STATUS_ICON.get(r.status,'?')} [{r.test_id}] {r.test_name}" for r in results]
        selected = st.selectbox("Select a test to inspect", result_labels)

        if selected:
            idx    = result_labels.index(selected)
            detail = results[idx]

            col1, col2 = st.columns(2)
            with col1:
                st.markdown(f"**Question:** {detail.question}")
                st.markdown(f"**Repo:** `{detail.repo or 'all'}`")
                st.markdown(f"**Latency:** `{detail.latency_ms:.0f} ms`")
                st.markdown(f"**Retrieval hit:** {'✅' if detail.retrieval_hit else '❌'}"
                            + (f"  (rank {detail.retrieval_rank})" if detail.retrieval_rank else ""))
                st.markdown(f"**Answer pass:** {'✅' if detail.answer_pass else '❌'}")
                if detail.matched_keywords:
                    st.markdown(f"**Matched keywords:** `{'`, `'.join(detail.matched_keywords)}`")
                if detail.missing_keywords:
                    st.markdown(f"**Missing keywords:** `{'`, `'.join(detail.missing_keywords)}`")
                if detail.error:
                    st.error(f"Error: {detail.error}")

            with col2:
                if detail.answer:
                    st.markdown("**Answer:**")
                    st.markdown(detail.answer)

            if detail.sources:
                with st.expander(f"Retrieved sources ({len(detail.sources)})", expanded=True):
                    for i, src in enumerate(detail.sources):
                        meta      = src.get("meta") or {}
                        file_path = (meta.get("file") or src.get("file", "")).replace("\\", "/")
                        symbol    = meta.get("symbol", "")
                        s_line    = meta.get("start_line", "")
                        e_line    = meta.get("end_line", "")
                        repo      = src.get("repo", "")
                        score     = src.get("score")
                        text      = src.get("text") or meta.get("text", "")

                        label = f"#{i+1}  "
                        if repo:      label += f"`{repo}` · "
                        if file_path: label += f"`{file_path}` "
                        if symbol:    label += f"· `{symbol}` "
                        if s_line:    label += f"L{s_line}–{e_line} "
                        if score is not None: label += f"· {score*100:.0f}%"

                        st.markdown(label)
                        if text:
                            st.code(text[:1200] + ("…" if len(text) > 1200 else ""), language="python")


# ── Tab 2: Test Cases ─────────────────────────────────────────────
with tabs[1]:
    st.markdown("### Test Cases")
    st.caption("Edit `eval/test_cases.json` directly, or use the **Add Test Case** tab to create new ones.")

    if not st.session_state.test_cases:
        st.info("No test cases loaded.", icon="ℹ️")
    else:
        for i, tc in enumerate(st.session_state.test_cases):
            with st.expander(f"[{tc.id}]  {tc.name}", expanded=False):
                col1, col2 = st.columns([3, 1])
                with col1:
                    st.markdown(f"**Question:** {tc.question}")
                    st.markdown(f"**Repo:** `{tc.repo or 'all'}`  |  **Top-k:** `{tc.top_k}`")
                    if tc.expected_files:
                        st.markdown(f"**Expected files:** `{'`, `'.join(tc.expected_files)}`")
                    if tc.expected_keywords:
                        st.markdown(f"**Expected keywords:** `{'`, `'.join(tc.expected_keywords)}`")
                    if tc.notes:
                        st.caption(tc.notes)
                with col2:
                    if st.button("🗑 Delete", key=f"del_{tc.id}"):
                        st.session_state.test_cases.pop(i)
                        save_test_cases(st.session_state.test_cases, TEST_CASES_PATH)
                        st.rerun()


# ── Tab 3: Add Test Case ──────────────────────────────────────────
with tabs[2]:
    st.markdown("### Add a New Test Case")

    with st.form("add_tc_form", clear_on_submit=True):
        tc_name     = st.text_input("Name *", placeholder="e.g. Auth middleware — token check")
        tc_question = st.text_area("Question *", placeholder="Ask the question exactly as a developer would type it", height=80)
        tc_repo     = st.text_input("Repo (leave blank for all repos)", placeholder="oeav2")

        col1, col2 = st.columns(2)
        with col1:
            tc_files = st.text_input(
                "Expected files (comma-separated)",
                placeholder="auth.py, middleware.py",
                help="Partial filename match — e.g. 'auth.py' matches 'app/api/auth.py'"
            )
        with col2:
            tc_keywords = st.text_input(
                "Expected keywords in answer (comma-separated)",
                placeholder="token, Bearer, HTTPBearer",
            )

        tc_notes  = st.text_input("Notes (optional)", placeholder="What this test is checking")
        submitted = st.form_submit_button("Add Test Case", type="primary")

        if submitted:
            if not tc_name or not tc_question:
                st.error("Name and Question are required.")
            else:
                new_tc = TestCase(
                    id                = f"tc_{uuid.uuid4().hex[:6]}",
                    name              = tc_name.strip(),
                    question          = tc_question.strip(),
                    repo              = tc_repo.strip() or None,
                    top_k             = 5,
                    expected_files    = [f.strip() for f in tc_files.split(",")    if f.strip()],
                    expected_keywords = [k.strip() for k in tc_keywords.split(",") if k.strip()],
                    notes             = tc_notes.strip(),
                )
                st.session_state.test_cases.append(new_tc)
                save_test_cases(st.session_state.test_cases, TEST_CASES_PATH)
                st.success(f"Added: **{new_tc.name}** (`{new_tc.id}`)", icon="✅")
