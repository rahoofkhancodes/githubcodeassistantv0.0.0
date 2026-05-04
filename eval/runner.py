"""Evaluation engine for the GitHub Code Assistant.

Runs a list of test cases against the live API and produces structured
results covering three dimensions:

  1. Retrieval quality  — did the right file/symbol appear in sources?
  2. Answer quality     — does the answer contain the expected keywords?
  3. Latency           — how long did the full round-trip take?

Usage (programmatic):
    from eval.runner import EvalRunner
    runner = EvalRunner(api_base="http://localhost:8000")
    results = runner.run_all(test_cases)

Usage (CLI):
    python -m eval.runner --cases eval/test_cases.json
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Optional

import requests


# ── Data models ───────────────────────────────────────────────────

@dataclass
class TestCase:
    id:                str
    name:              str
    question:          str
    repo:              Optional[str]        = None
    top_k:             int                  = 5
    expected_files:    list[str]            = field(default_factory=list)
    expected_keywords: list[str]            = field(default_factory=list)
    notes:             str                  = ""

    @classmethod
    def from_dict(cls, d: dict) -> "TestCase":
        return cls(
            id                = d.get("id", ""),
            name              = d.get("name", ""),
            question          = d.get("question", ""),
            repo              = d.get("repo"),
            top_k             = d.get("top_k", 5),
            expected_files    = d.get("expected_files", []),
            expected_keywords = d.get("expected_keywords", []),
            notes             = d.get("notes", ""),
        )

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class TestResult:
    # Input
    test_id:   str
    test_name: str
    question:  str
    repo:      Optional[str]

    # Outcome
    status:        str        # "pass" | "partial" | "fail" | "error"
    latency_ms:    float

    # Retrieval
    retrieval_hit:          bool          # expected file found in sources
    retrieval_rank:         Optional[int] # 1-based rank of first hit (None if miss)
    sources_returned:       int
    sources:                list[dict]    = field(default_factory=list)

    # Answer
    answer:                 str           = ""
    answer_pass:            bool          = False
    missing_keywords:       list[str]     = field(default_factory=list)
    matched_keywords:       list[str]     = field(default_factory=list)

    # Error detail (if status == "error")
    error:                  str           = ""

    def to_dict(self) -> dict:
        return asdict(self)

    @property
    def retrieval_score(self) -> float:
        """MRR contribution: 1/rank if hit, 0 if miss."""
        if self.retrieval_hit and self.retrieval_rank:
            return 1.0 / self.retrieval_rank
        return 0.0


@dataclass
class EvalSummary:
    total:              int
    passed:             int    # both retrieval + answer pass
    partial:            int    # one of retrieval/answer passed
    failed:             int    # both failed (but no API error)
    errors:             int    # API/network error

    hit_rate:           float  # % tests where expected file appeared in sources
    answer_pass_rate:   float  # % tests where all expected keywords found
    mrr:                float  # Mean Reciprocal Rank
    avg_latency_ms:     float
    p95_latency_ms:     float

    def to_dict(self) -> dict:
        return asdict(self)


# ── Runner ────────────────────────────────────────────────────────

class EvalRunner:
    """Runs test cases against the live API and collects metrics."""

    def __init__(self, api_base: str = "http://localhost:8000", user_id: str = "eval_runner"):
        self.api_base = api_base.rstrip("/")
        self.user_id  = user_id

    # ── Single test ───────────────────────────────────────────────

    def ping(self) -> bool:
        """Return True if the API server is reachable."""
        try:
            requests.get(f"{self.api_base}/health/live", timeout=3)
            return True
        except requests.exceptions.ConnectionError:
            return False
        except Exception:
            return False

    def run_one(self, tc: TestCase) -> TestResult:
        """Run a single test case. Always returns a TestResult, never raises."""
        t0 = time.perf_counter()
        try:
            payload: dict = {"user_id": self.user_id, "question": tc.question}
            if tc.repo:
                payload["repo"] = tc.repo

            resp = requests.post(
                f"{self.api_base}/ask",
                json=payload,
                timeout=60,
            )
            resp.raise_for_status()
            data = resp.json()

        except requests.exceptions.ConnectionError:
            latency = (time.perf_counter() - t0) * 1000
            return TestResult(
                test_id=tc.id, test_name=tc.name,
                question=tc.question, repo=tc.repo,
                status="error", latency_ms=round(latency, 1),
                retrieval_hit=False, retrieval_rank=None,
                sources_returned=0,
                error=f"Cannot connect to {self.api_base} — is the server running?",
            )
        except Exception as exc:
            latency = (time.perf_counter() - t0) * 1000
            return TestResult(
                test_id=tc.id, test_name=tc.name,
                question=tc.question, repo=tc.repo,
                status="error", latency_ms=round(latency, 1),
                retrieval_hit=False, retrieval_rank=None,
                sources_returned=0, error=str(exc),
            )

        latency = (time.perf_counter() - t0) * 1000
        answer  = data.get("answer", "")
        sources = data.get("sources", [])

        # ── Retrieval check ───────────────────────────────────────
        retrieval_hit  = False
        retrieval_rank = None

        if tc.expected_files:
            for rank, src in enumerate(sources, start=1):
                # Check both src["file"] and src["meta"]["file"]
                src_file = (src.get("file") or "").replace("\\", "/")
                meta_file = (
                    (src.get("meta") or {}).get("file") or ""
                ).replace("\\", "/")

                for expected in tc.expected_files:
                    exp = expected.replace("\\", "/")
                    if exp in src_file or exp in meta_file:
                        retrieval_hit  = True
                        retrieval_rank = rank
                        break
                if retrieval_hit:
                    break
        else:
            # No expected files specified — retrieval always passes
            retrieval_hit  = True
            retrieval_rank = 1

        # ── Answer check ──────────────────────────────────────────
        answer_lower    = answer.lower()
        matched         = [kw for kw in tc.expected_keywords if kw.lower() in answer_lower]
        missing         = [kw for kw in tc.expected_keywords if kw.lower() not in answer_lower]
        answer_pass     = len(missing) == 0  # all keywords present (or none required)

        # ── Overall status ────────────────────────────────────────
        if retrieval_hit and answer_pass:
            status = "pass"
        elif retrieval_hit or answer_pass:
            status = "partial"
        else:
            status = "fail"

        return TestResult(
            test_id=tc.id, test_name=tc.name,
            question=tc.question, repo=tc.repo,
            status=status, latency_ms=round(latency, 1),
            retrieval_hit=retrieval_hit, retrieval_rank=retrieval_rank,
            sources_returned=len(sources), sources=sources,
            answer=answer, answer_pass=answer_pass,
            matched_keywords=matched, missing_keywords=missing,
        )

    # ── Full suite ────────────────────────────────────────────────

    def run_all(
        self,
        test_cases: list[TestCase],
        progress_callback=None,   # callable(i, total, result) for streaming UI updates
    ) -> tuple[list[TestResult], EvalSummary]:
        """Run all test cases and return (results, summary).

        progress_callback is called after each test with (index, total, TestResult)
        so a UI can update a progress bar in real time.
        """
        results: list[TestResult] = []

        for i, tc in enumerate(test_cases):
            result = self.run_one(tc)
            results.append(result)
            if progress_callback:
                progress_callback(i + 1, len(test_cases), result)

        summary = self._summarise(results)
        return results, summary

    # ── Metrics ───────────────────────────────────────────────────

    @staticmethod
    def _summarise(results: list[TestResult]) -> EvalSummary:
        if not results:
            return EvalSummary(0, 0, 0, 0, 0, 0.0, 0.0, 0.0, 0.0, 0.0)

        non_errors = [r for r in results if r.status != "error"]
        latencies  = [r.latency_ms for r in results]

        hit_rate        = sum(r.retrieval_hit for r in non_errors) / len(non_errors) if non_errors else 0
        answer_pass_rate = sum(r.answer_pass  for r in non_errors) / len(non_errors) if non_errors else 0
        mrr             = sum(r.retrieval_score for r in non_errors) / len(non_errors) if non_errors else 0

        latencies_sorted = sorted(latencies)
        avg_lat = sum(latencies) / len(latencies)
        p95_idx = max(0, int(len(latencies_sorted) * 0.95) - 1)
        p95_lat = latencies_sorted[p95_idx]

        return EvalSummary(
            total   = len(results),
            passed  = sum(r.status == "pass"    for r in results),
            partial = sum(r.status == "partial" for r in results),
            failed  = sum(r.status == "fail"    for r in results),
            errors  = sum(r.status == "error"   for r in results),
            hit_rate         = round(hit_rate, 3),
            answer_pass_rate = round(answer_pass_rate, 3),
            mrr              = round(mrr, 3),
            avg_latency_ms   = round(avg_lat, 1),
            p95_latency_ms   = round(p95_lat, 1),
        )


# ── Test case loader ──────────────────────────────────────────────

def load_test_cases(path: str | Path) -> list[TestCase]:
    with open(path) as f:
        raw = json.load(f)
    return [TestCase.from_dict(d) for d in raw]


def save_test_cases(cases: list[TestCase], path: str | Path):
    with open(path, "w") as f:
        json.dump([c.to_dict() for c in cases], f, indent=2)


# ── CLI ───────────────────────────────────────────────────────────

if __name__ == "__main__":
    import argparse, sys

    parser = argparse.ArgumentParser(description="Run evaluation suite against the Code Assistant API")
    parser.add_argument("--cases",   default="eval/test_cases.json", help="Path to test cases JSON")
    parser.add_argument("--api",     default="http://localhost:8000",  help="API base URL")
    parser.add_argument("--out",     default=None, help="Save results JSON to this path")
    args = parser.parse_args()

    cases   = load_test_cases(args.cases)
    runner  = EvalRunner(api_base=args.api)

    if not runner.ping():
        print(f"ERROR: Cannot reach {args.api}")
        print("Start the server first:  uvicorn app.main:app --reload --port 8000")
        sys.exit(1)

    print(f"Running {len(cases)} test cases against {args.api}\n")

    def progress(i, total, result):
        icon = {"pass": "✅", "partial": "🟡", "fail": "❌", "error": "💥"}.get(result.status, "?")
        print(f"  [{i:>2}/{total}] {icon}  {result.test_name:<40}  {result.latency_ms:>6.0f} ms")

    results, summary = runner.run_all(cases, progress_callback=progress)

    print(f"""
{'─'*55}
Results
{'─'*55}
  Total tests   : {summary.total}
  Passed        : {summary.passed}
  Partial       : {summary.partial}
  Failed        : {summary.failed}
  Errors        : {summary.errors}

  Hit Rate      : {summary.hit_rate*100:.1f}%
  Answer Pass   : {summary.answer_pass_rate*100:.1f}%
  MRR           : {summary.mrr:.3f}
  Avg latency   : {summary.avg_latency_ms:.0f} ms
  P95 latency   : {summary.p95_latency_ms:.0f} ms
{'─'*55}""")

    if args.out:
        out = {"summary": summary.to_dict(), "results": [r.to_dict() for r in results]}
        with open(args.out, "w") as f:
            json.dump(out, f, indent=2)
        print(f"Results saved to {args.out}")
