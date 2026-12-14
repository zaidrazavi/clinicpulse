"""Retrieval eval for the clinic knowledge base: recall@k and MRR.

    python -m evals.retrieval            # prints metrics + misses, writes evals/results/retrieval.json
    python -m evals.retrieval --gate     # exit 1 below thresholds (used in CI)
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent))

from app import kb  # noqa: E402

CASES = ROOT / "retrieval.jsonl"
GATE = {"recall@1": 0.80, "recall@3": 0.95, "mrr": 0.85}


def evaluate(cases: list[dict], index: kb.BM25) -> dict:
    r1 = r3 = 0
    rr = 0.0
    misses = []
    for c in cases:
        ids = [h.chunk.id for h in index.search(c["q"], k=5)]
        rank = next((i + 1 for i, x in enumerate(ids) if x in c["relevant"]), None)
        r1 += rank == 1
        r3 += bool(rank and rank <= 3)
        rr += 1 / rank if rank else 0
        if rank != 1:
            misses.append({"q": c["q"], "want": c["relevant"], "got_top3": ids[:3], "rank": rank})
    n = len(cases)
    return {"n": n, "chunks": len(index.chunks), "recall@1": round(r1 / n, 4), "recall@3": round(r3 / n, 4),
            "mrr": round(rr / n, 4), "misses": misses}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--gate", action="store_true")
    args = ap.parse_args(argv)
    cases = [json.loads(x) for x in CASES.read_text(encoding="utf-8").splitlines() if x.strip()]
    m = evaluate(cases, kb.default_index())
    (ROOT / "results").mkdir(exist_ok=True)
    (ROOT / "results" / "retrieval.json").write_text(json.dumps(m, indent=1), encoding="utf-8")
    print(f"retrieval: {m['n']} queries over {m['chunks']} chunks — "
          f"recall@1={m['recall@1']} recall@3={m['recall@3']} MRR={m['mrr']}")
    for miss in m["misses"]:
        print(f"  rank={miss['rank']}  {miss['q']!r}  want={miss['want']}  got={miss['got_top3']}")
    if args.gate:
        bad = [f"{k} {m[k]} < {v}" for k, v in GATE.items() if m[k] < v]
        for b in bad:
            print("  GATE FAIL", b)
        return 1 if bad else 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
