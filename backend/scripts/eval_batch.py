"""Reproducible evaluation runner for Nori RAG with backoff and summary metrics.

Does not fabricate or substitute mocked answers when live API calls fail.
"""
import argparse
import asyncio
import json
import math
import statistics
import sys
import time
from pathlib import Path

import httpx

sys.stdout.reconfigure(encoding="utf-8")

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CASES = PROJECT_ROOT / "data/demo-doanh-nghiep/minh-an/evaluation/cases.json"
DEFAULT_OUTPUT = PROJECT_ROOT / "artifacts/evaluation_nori_live.json"


def doc_code(title: str) -> str:
    return (title or "").split(" | ")[0].strip()


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, math.ceil(p * len(ordered)) - 1))
    return round(ordered[idx], 2)


def compute_summary(results: list[dict], args) -> dict:
    total = len(results)
    modes: dict[str, int] = {}
    latencies = [r["elapsed_sec"] for r in results if isinstance(r.get("elapsed_sec"), (int, float))]
    calls = [
        r["agent_run"]["model_calls"]
        for r in results
        if isinstance(r.get("agent_run"), dict) and isinstance(r["agent_run"].get("model_calls"), int)
    ]
    recalls, precisions, hits, mrrs = [], [], [], []
    for r in results:
        mode = r.get("answer_mode") or "unknown"
        modes[mode] = modes.get(mode, 0) + 1
        expected = {s for s in (r.get("expected_sources") or []) if s and s != "Kiểm tra cách ly không gian"}
        if not expected:
            continue
        seen = []
        for s in r.get("sources") or []:
            code = doc_code(s.get("title", ""))
            if code and code not in seen:
                seen.append(code)
        matched = expected.intersection(seen)
        recalls.append(len(matched) / len(expected))
        precisions.append(len(matched) / len(seen) if seen else 0.0)
        hits.append(1.0 if matched else 0.0)
        mrrs.append(next((1.0 / i for i, c in enumerate(seen, 1) if c in expected), 0.0))

    avg = lambda xs: round(sum(xs) / len(xs), 4) if xs else 0.0
    return {
        "total_cases": total,
        "config": {
            "api_url": args.api_url,
            "tenant_id": args.tenant,
            "mode": args.mode,
            "agentic": args.agentic,
            "model_profile": args.model_profile,
        },
        "answer_modes": modes,
        "verified_rate": round(modes.get("verified", 0) / total, 4) if total else 0.0,
        "extractive_rate": round(modes.get("extractive", 0) / total, 4) if total else 0.0,
        "no_evidence_rate": round(modes.get("no_evidence", 0) / total, 4) if total else 0.0,
        "error_rate": round((modes.get("error", 0) + modes.get("exception", 0)) / total, 4) if total else 0.0,
        "retrieval_cases": len(recalls),
        "doc_recall_at_k": avg(recalls),
        "doc_precision_at_k": avg(precisions),
        "hit_at_k": avg(hits),
        "mrr": avg(mrrs),
        "latency_mean_sec": round(statistics.mean(latencies), 2) if latencies else 0.0,
        "latency_p50_sec": percentile(latencies, 0.50),
        "latency_p95_sec": percentile(latencies, 0.95),
        "mean_model_calls": round(statistics.mean(calls), 2) if calls else None,
    }


async def run_case(client: httpx.AsyncClient, case: dict, args) -> dict:
    payload = {
        "query": case["question"],
        "tenant_id": args.tenant,
        "mode": args.mode,
        "agentic": args.agentic,
    }
    if args.model_profile:
        payload["model_profile"] = args.model_profile

    last_result = None
    for attempt in range(args.max_retries + 1):
        start_t = time.perf_counter()
        try:
            resp = await client.post(args.api_url, json=payload)
            elapsed = round(time.perf_counter() - start_t, 2)
            if resp.status_code == 200:
                data = resp.json()
                answer_mode = data.get("answer_mode")
                failure = data.get("failure_reason") or ""
                sources = [
                    {"title": s.get("title", ""), "source_type": s.get("source_type", ""), "document_id": s.get("document_id")}
                    for s in (data.get("sources") or [])
                ]
                last_result = {
                    "id": case["id"],
                    "type": case.get("type", ""),
                    "question": case["question"],
                    "expected": case.get("expected", ""),
                    "expected_sources": case.get("sources", []),
                    "answer": data.get("answer", ""),
                    "answer_mode": answer_mode,
                    "failure_reason": data.get("failure_reason"),
                    "model_used": data.get("model_used"),
                    "sources": sources,
                    "agent_run": data.get("agent_run"),
                    "steps": data.get("thought_process", []),
                    "elapsed_sec": elapsed,
                    "attempts": attempt + 1,
                }
                if data.get("conversation_id") and not args.keep_conversations:
                    try:
                        base = args.api_url.rsplit("/api/", 1)[0]
                        await client.delete(
                            f"{base}/api/conversations/{data['conversation_id']}",
                            params={"tenant_id": args.tenant} if args.tenant else None,
                            timeout=10.0,
                        )
                    except Exception:
                        pass
                # Retry cleanly only on transient upstream 429/502/503/504 surfaced inside failure_reason.
                if answer_mode == "extractive" and any(code in failure for code in ("(429)", "(502)", "(503)", "(504)")) and attempt < args.max_retries:
                    wait = args.delay * (2 ** attempt)
                    print(f"    -> transient ({failure}); retrying in {wait:.1f}s...", flush=True)
                    await asyncio.sleep(wait)
                    continue
                return last_result

            last_result = {
                "id": case["id"],
                "type": case.get("type", ""),
                "question": case["question"],
                "expected": case.get("expected", ""),
                "expected_sources": case.get("sources", []),
                "answer": f"ERROR: HTTP {resp.status_code}",
                "answer_mode": "error",
                "failure_reason": resp.text[:300],
                "sources": [],
                "agent_run": None,
                "steps": [],
                "elapsed_sec": elapsed,
                "attempts": attempt + 1,
            }
            if resp.status_code in (429, 502, 503, 504) and attempt < args.max_retries:
                await asyncio.sleep(args.delay * (2 ** attempt))
                continue
            return last_result
        except Exception as exc:
            elapsed = round(time.perf_counter() - start_t, 2)
            last_result = {
                "id": case["id"],
                "type": case.get("type", ""),
                "question": case["question"],
                "expected": case.get("expected", ""),
                "expected_sources": case.get("sources", []),
                "answer": f"EXCEPTION: {type(exc).__name__}",
                "answer_mode": "exception",
                "failure_reason": str(exc)[:300],
                "sources": [],
                "agent_run": None,
                "steps": [],
                "elapsed_sec": elapsed,
                "attempts": attempt + 1,
            }
            if attempt < args.max_retries:
                await asyncio.sleep(args.delay * (2 ** attempt))
                continue
            return last_result
    return last_result


async def run_eval(args):
    cases = json.loads(Path(args.cases).read_text(encoding="utf-8"))
    if args.exclude_isolation:
        cases = [c for c in cases if c.get("id") != "T19"]
    if args.limit:
        cases = cases[: args.limit]

    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    results = []
    print(
        f"Evaluating {len(cases)} cases | mode={args.mode} | agentic={args.agentic} | model={args.model_profile or 'default'}",
        flush=True,
    )
    async with httpx.AsyncClient(timeout=240.0) as client:
        for idx, case in enumerate(cases, 1):
            print(f"[{idx}/{len(cases)}] {case['id']} ({case.get('type','')})", flush=True)
            row = await run_case(client, case, args)
            results.append(row)
            print(
                f"  -> {row['elapsed_sec']}s | mode={row['answer_mode']} | sources={len(row['sources'])} | attempts={row['attempts']}"
                + (f" | fail={row['failure_reason']}" if row.get("failure_reason") else ""),
                flush=True,
            )
            payload = {"summary": compute_summary(results, args), "results": results}
            output_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            if idx < len(cases):
                await asyncio.sleep(args.delay)

    summary = compute_summary(results, args)
    print("\n=== SUMMARY ===")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"Saved: {output_path}")


def main():
    parser = argparse.ArgumentParser(description="Evaluate Nori RAG live against API.")
    parser.add_argument("--api-url", default="http://127.0.0.1:8000/api/query")
    parser.add_argument("--cases", default=str(DEFAULT_CASES))
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT))
    parser.add_argument("--tenant", default="minh_an_demo")
    parser.add_argument("--mode", choices=["hybrid", "documents"], default="documents")
    parser.add_argument("--model-profile", default="gemini::gemini-2.5-flash")
    parser.add_argument("--agentic", dest="agentic", action="store_true", default=False)
    parser.add_argument("--no-agentic", dest="agentic", action="store_false")
    parser.add_argument("--delay", type=float, default=3.5)
    parser.add_argument("--max-retries", type=int, default=2)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--exclude-isolation", action="store_true", default=True)
    parser.add_argument("--keep-conversations", action="store_true", default=False)
    args = parser.parse_args()
    asyncio.run(run_eval(args))


if __name__ == "__main__":
    main()
