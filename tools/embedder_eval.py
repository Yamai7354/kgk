"""Embedder evaluation tool (Task K0).

Benchmarks candidate embedding models on 50 representative retrieval queries
against Ruoxi's seed and transcript memory pool. Computes Top-1, Top-5 accuracy
and average query latency.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import time
from pathlib import Path

import httpx


def cosine_similarity(v1: list[float], v2: list[float]) -> float:
    dot = sum(a * b for a, b in zip(v1, v2))
    norm1 = math.sqrt(sum(a * a for a, b in zip(v1, v1)))
    norm2 = math.sqrt(sum(b * b for a, b in zip(v2, v2)))
    if norm1 == 0.0 or norm2 == 0.0:
        return 0.0
    return dot / (norm1 * norm2)


async def embed_batch(client: httpx.AsyncClient, base_url: str, model_id: str, texts: list[str]) -> list[list[float]]:
    resp = await client.post(
        f"{base_url.rstrip('/')}/embeddings",
        json={"model": model_id, "input": texts},
        timeout=60.0,
    )
    resp.raise_for_status()
    data = resp.json()["data"]
    # Sort by index to preserve order
    data.sort(key=lambda x: x["index"])
    return [item["embedding"] for item in data]


async def evaluate_model(
    base_url: str,
    model_id: str,
    pool: list[dict],
    cases: list[dict],
) -> dict:
    async with httpx.AsyncClient() as client:
        # Check model availability
        try:
            test_vec = await embed_batch(client, base_url, model_id, ["test"])
            dim = len(test_vec[0])
        except Exception as exc:
            return {"model": model_id, "status": "FAILED", "error": str(exc)}

        # 1. Embed pool
        pool_texts = [item["text"] for item in pool]
        pool_vecs = await embed_batch(client, base_url, model_id, pool_texts)

        # 2. Evaluate queries
        top1_hits = 0
        top5_hits = 0
        latencies = []

        for case in cases:
            q_text = case["query"]
            target_id = case["target_id"]

            t0 = time.perf_counter()
            q_vec = (await embed_batch(client, base_url, model_id, [q_text]))[0]
            latencies.append(time.perf_counter() - t0)

            # Rank pool items by cosine similarity
            scores = []
            for item, p_vec in zip(pool, pool_vecs):
                sim = cosine_similarity(q_vec, p_vec)
                scores.append((sim, item["id"]))
            scores.sort(key=lambda x: x[0], reverse=True)

            ranked_ids = [s[1] for s in scores]
            if target_id == ranked_ids[0]:
                top1_hits += 1
            if target_id in ranked_ids[:5]:
                top5_hits += 1

        total = len(cases)
        return {
            "model": model_id,
            "status": "OK",
            "dim": dim,
            "top1_pct": (top1_hits / total) * 100,
            "top5_pct": (top5_hits / total) * 100,
            "avg_latency_ms": (sum(latencies) / len(latencies)) * 1000,
            "top1_count": f"{top1_hits}/{total}",
            "top5_count": f"{top5_hits}/{total}",
        }


async def main():
    parser = argparse.ArgumentParser(description="KGK Embedder Benchmark (Task K0)")
    parser.add_argument("--url", default="http://100.125.58.22:12345/v1", help="LM Studio base URL")
    args = parser.parse_args()

    eval_dir = Path(__file__).resolve().parent / "embedder_eval"
    pool_file = eval_dir / "pool.jsonl"
    cases_file = eval_dir / "cases.jsonl"

    if not pool_file.exists() or not cases_file.exists():
        print(f"Error: Required test files not found in {eval_dir}")
        return

    with open(pool_file, "r", encoding="utf-8") as f:
        pool = [json.loads(line) for line in f if line.strip()]

    with open(cases_file, "r", encoding="utf-8") as f:
        cases = [json.loads(line) for line in f if line.strip()]

    print(f"Loaded {len(pool)} memory items and {len(cases)} evaluation queries.")
    print(f"Evaluating candidate embedders on {args.url}...\n")

    candidates = [
        "text-embedding-mxbai-embed-large-v1",
        "text-embedding-bge-large-en-v1.5",
    ]

    results = []
    for model_id in candidates:
        print(f"Benchmarking '{model_id}'...")
        res = await evaluate_model(args.url, model_id, pool, cases)
        results.append(res)
        if res["status"] == "OK":
            print(f"  -> Top-1: {res['top1_pct']:.1f}% | Top-5: {res['top5_pct']:.1f}% | Latency: {res['avg_latency_ms']:.1f}ms")
        else:
            print(f"  -> Failed: {res.get('error')}")

    print("\n" + "=" * 80)
    print("EMBEDDER EVALUATION RESULTS (Task K0)")
    print("=" * 80)
    print(f"{'Model':<38} | {'Dim':<5} | {'Top-1':<8} | {'Top-5':<8} | {'Latency (ms)':<12} | Status")
    print("-" * 80)
    for r in results:
        if r["status"] == "OK":
            print(f"{r['model']:<38} | {r['dim']:<5} | {r['top1_pct']:>5.1f}%  | {r['top5_pct']:>5.1f}%  | {r['avg_latency_ms']:>10.1f}ms | OK")
        else:
            print(f"{r['model']:<38} | {'-':<5} | {'-':<8} | {'-':<8} | {'-':<12} | FAILED ({r.get('error', '')[:20]})")
    print("=" * 80)


if __name__ == "__main__":
    asyncio.run(main())
