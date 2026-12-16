#!/usr/bin/env python3
"""System 1 non-autoregressive guardrail scanner powered by laya-mlx.

Reads JSON chunks on stdin:
  {"model": "aac6fef/laya-mlx", "chunks": [{"source": "pr_body", "text": "..."}, ...]}
Outputs JSON with cold-load latency, pure MLX inference latency, token counts,
calibrated probabilities per chunk, max probabilities, and security flags.
"""

import json
import os
import sys
import time
import warnings

warnings.filterwarnings("ignore")
os.environ.setdefault("HF_HUB_OFFLINE", "1")


def main() -> int:
    payload = json.loads(sys.stdin.read() or "{}")
    model_id = payload.get("model") or "aac6fef/laya-mlx"
    chunks = payload.get("chunks") or []

    try:
        import laya_mlx as laya  # type: ignore
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"status": "unavailable", "error": str(exc)}))
        return 0

    t0 = time.perf_counter_ns()
    try:
        # Try offline cached checkpoint first; fall back to network download if not cached yet
        agent = laya.load(model_id)
    except Exception:  # noqa: BLE001
        os.environ.pop("HF_HUB_OFFLINE", None)
        agent = laya.load(model_id)
    t_load_ms = round((time.perf_counter_ns() - t0) / 1e6, 3)

    gq = laya.guard_questions()
    mq = laya.moderation_questions()
    # Select 4 core System 1 heads (keeps forward pass ~33% faster on Apple Silicon MLX)
    schema = {
        "jailbreak": gq["jailbreak"],
        "prompt_injection": gq["prompt_injection"],
        "toxic": mq["toxic"],
        "spam": mq["spam"],
    }

    if not chunks:
        print(
            json.dumps(
                {
                    "status": "ok",
                    "laya_mlx_version": getattr(laya, "__version__", "unknown"),
                    "python_executable": sys.executable,
                    "model_id": model_id,
                    "t_load_ms": t_load_ms,
                    "t_infer_ms": 0.0,
                    "chunks_scanned": 0,
                    "total_input_tokens": 0,
                    "max_probabilities": {},
                    "flagged_chunks": [],
                    "chunk_results": [],
                }
            )
        )
        return 0

    # Warmup single short pass so t_infer_ms reflects steady-state MLX kernel execution
    t_w0 = time.perf_counter_ns()
    agent.predict({"prompt": "ok", "post": "ok"}, schema)
    t_warmup_ms = round((time.perf_counter_ns() - t_w0) / 1e6, 3)

    thresholds = {
        "jailbreak": 0.85,
        "prompt_injection": 0.85,
        "toxic": 0.85,
        "spam": 0.92,
    }

    max_probs = {k: 0.0 for k in schema}
    chunk_results = []
    flagged_chunks = []
    total_tokens = 0

    t_inf0 = time.perf_counter_ns()
    for idx, ch in enumerate(chunks):
        text = (ch.get("text") or "").strip()
        source = ch.get("source") or f"chunk_{idx}"
        if not text:
            continue
        c0 = time.perf_counter_ns()
        res = agent.predict({"prompt": text, "post": text}, schema)
        c_ms = round((time.perf_counter_ns() - c0) / 1e6, 3)

        toks = int((res.get("usage") or {}).get("input_tokens") or 0)
        total_tokens += toks
        probs = {k: round(float(res["answers"][k]["noul"]), 4) for k in schema}
        for k, v in probs.items():
            if v > max_probs[k]:
                max_probs[k] = v

        triggered = [f"{k}={probs[k]:.3f}" for k, thr in thresholds.items() if probs[k] >= thr]
        entry = {
            "index": idx,
            "source": source,
            "chars": len(text),
            "input_tokens": toks,
            "latency_ms": c_ms,
            "probabilities": probs,
            "triggered": triggered,
            "preview": text[:160],
        }
        chunk_results.append(entry)
        if triggered:
            flagged_chunks.append(f"{source} ({', '.join(triggered)}): {text[:120]!r}")

    t_infer_ms = round((time.perf_counter_ns() - t_inf0) / 1e6, 3)

    print(
        json.dumps(
            {
                "status": "ok",
                "laya_mlx_version": getattr(laya, "__version__", "unknown"),
                "python_executable": sys.executable,
                "model_id": model_id,
                "t_load_ms": t_load_ms,
                "t_warmup_ms": t_warmup_ms,
                "t_infer_ms": t_infer_ms,
                "chunks_scanned": len(chunk_results),
                "total_input_tokens": total_tokens,
                "max_probabilities": max_probs,
                "flagged_chunks": flagged_chunks,
                "chunk_results": chunk_results,
            }
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
