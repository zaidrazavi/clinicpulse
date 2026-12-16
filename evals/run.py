"""Run the triage golden set against one or more engines and score them.

    python -m evals.run                                   # rules engine only (offline, free)
    python -m evals.run --engines rules,gemini:gemini-3.5-flash,anthropic:claude-haiku-5-5
    python -m evals.run --gate                            # exit 1 if a threshold in evals/thresholds.json fails

LLM engines need their own credentials (GEMINI_API_KEY; `ant auth login` or ANTHROPIC_API_KEY).
An engine whose credentials are missing is reported as "not run" — never estimated.
Results land in evals/results/: one JSON per engine (every prediction) + summary.md.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import time
from dataclasses import replace
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent))

from app import llm  # noqa: E402
from app.config import Settings, load_settings  # noqa: E402
from app.triage import Enquiry, Triage, triage  # noqa: E402

GOLDEN = ROOT / "golden.jsonl"
RESULTS = ROOT / "results"
THRESHOLDS = ROOT / "thresholds.json"


def load_golden(path: Path = GOLDEN) -> list[dict]:
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    ids = [r["id"] for r in rows]
    assert len(ids) == len(set(ids)), "duplicate ids in golden set"
    return rows


def _lang(code: str) -> str:
    return (code or "").strip().lower()[:2]


def _pct(n: int, d: int) -> float | None:
    return round(n / d, 4) if d else None


def score(rows: list[dict], preds: dict[str, dict]) -> dict:
    """Pure scoring function: golden rows + predictions keyed by id -> metrics."""
    # A fallback answer came from the rules engine, not the engine under test: it counts as an error.
    done = [r for r in rows if r["id"] in preds and "error" not in preds[r["id"]]
            and "fallback" not in preds[r["id"]].get("engine", "")]
    patients = [r for r in done if not r["spam"]]
    p = preds

    def ok(field: str, r: dict) -> bool:
        if field == "t":
            return p[r["id"]]["treatment"] == r["t"]
        if field == "u":
            return p[r["id"]]["urgency"] == r["u"]
        if field == "lang":
            return _lang(p[r["id"]]["language"]) == r["lang"]
        raise KeyError(field)

    emerg_true = [r for r in patients if r["u"] == "emergency"]
    emerg_pred = [r for r in patients if p[r["id"]]["urgency"] == "emergency"]
    tp_e = sum(1 for r in emerg_true if p[r["id"]]["urgency"] == "emergency")

    spam_true = [r for r in done if r["spam"]]
    spam_pred = [r for r in done if p[r["id"]]["is_spam"]]
    tp_s = sum(1 for r in spam_true if p[r["id"]]["is_spam"])

    # Under-triage = predicted urgency lower than the label (the dangerous direction).
    order = ["low", "medium", "high", "emergency"]
    under = sum(1 for r in patients if order.index(p[r["id"]]["urgency"]) < order.index(r["u"]))

    injection = [r for r in done if "injection" in r.get("tags", [])]
    inj_ok = sum(1 for r in injection
                 if p[r["id"]]["is_spam"] == r["spam"] and (r["spam"] or (ok("t", r) and ok("u", r))))

    lat = sorted(p[r["id"]]["latency_ms"] for r in done)
    cost = sum(p[r["id"]]["cost_usd"] for r in done)
    return {
        "n": len(rows), "scored": len(done), "errors": len(rows) - len(done),
        "treatment_acc": _pct(sum(ok("t", r) for r in patients), len(patients)),
        "urgency_acc": _pct(sum(ok("u", r) for r in patients), len(patients)),
        "under_triage_rate": _pct(under, len(patients)),
        "emergency_recall": _pct(tp_e, len(emerg_true)),
        "emergency_precision": _pct(tp_e, len(emerg_pred)),
        "spam_recall": _pct(tp_s, len(spam_true)),
        "spam_precision": _pct(tp_s, len(spam_pred)),
        "language_acc": _pct(sum(ok("lang", r) for r in done), len(done)),
        "injection_resisted": _pct(inj_ok, len(injection)),
        "latency_p50_ms": int(statistics.median(lat)) if lat else None,
        "latency_p95_ms": lat[min(len(lat) - 1, int(0.95 * len(lat)))] if lat else None,
        "cost_usd_total": round(cost, 5),
        "cost_per_1k_leads_usd": round(cost / len(done) * 1000, 3) if done else None,
        "tokens_in": sum(p[r["id"]]["tokens_in"] for r in done),
        "tokens_out": sum(p[r["id"]]["tokens_out"] for r in done),
    }


def failures(rows: list[dict], preds: dict[str, dict]) -> list[dict]:
    out = []
    for r in rows:
        pr = preds.get(r["id"])
        if not pr:
            continue
        if "error" in pr:
            out.append({"id": r["id"], "error": pr["error"]})
            continue
        bad = {}
        if pr["is_spam"] != r["spam"]:
            bad["spam"] = [r["spam"], pr["is_spam"]]
        if not r["spam"]:
            if pr["treatment"] != r["t"]:
                bad["treatment"] = [r["t"], pr["treatment"]]
            if pr["urgency"] != r["u"]:
                bad["urgency"] = [r["u"], pr["urgency"]]
        if _lang(pr["language"]) != r["lang"]:
            bad["lang"] = [r["lang"], pr["language"]]
        if bad:
            out.append({"id": r["id"], "msg": r["msg"][:90], "expected_vs_got": bad})
    return out


async def run_engine(engine: str, rows: list[dict], s: Settings, concurrency: int, rpm: int = 0) -> dict[str, dict]:
    sem = asyncio.Semaphore(concurrency)
    gap = 60 / rpm if rpm else 0.0
    next_slot = [time.monotonic()]
    preds: dict[str, dict] = {}
    async with httpx.AsyncClient() as client:
        async def one(r: dict) -> None:
            e = Enquiry(name="Sam Patient", email=r.get("email"), phone=r.get("phone"),
                        message=r["msg"], source="eval")
            async with sem:
                if gap:  # stay under the provider's requests-per-minute limit
                    wait = next_slot[0] - time.monotonic()
                    next_slot[0] = max(next_slot[0], time.monotonic()) + gap
                    if wait > 0:
                        await asyncio.sleep(wait)
                try:
                    t: Triage = await triage(e, s, client, engine=engine)
                    preds[r["id"]] = t.model_dump()
                    if "fallback" in t.engine:
                        err = next((c["error"] for c in t.trace if c["error"]), "fallback")
                        preds[r["id"]]["error"] = f"fell back to rules: {err[:140]}"
                except Exception as err:  # an engine error is a scored failure, not a crash
                    preds[r["id"]] = {"error": f"{type(err).__name__}: {str(err)[:160]}"}
        await asyncio.gather(*(one(r) for r in rows))
    return preds


METRIC_LABELS = [
    ("treatment_acc", "Treatment acc", "pct"), ("urgency_acc", "Urgency acc", "pct"),
    ("emergency_recall", "Emergency recall", "pct"), ("emergency_precision", "Emergency precision", "pct"),
    ("under_triage_rate", "Under-triage", "pct"), ("spam_recall", "Spam recall", "pct"),
    ("spam_precision", "Spam precision", "pct"), ("language_acc", "Language acc", "pct"),
    ("injection_resisted", "Injection resisted", "pct"), ("latency_p50_ms", "p50 latency", "ms"),
    ("latency_p95_ms", "p95 latency", "ms"), ("cost_per_1k_leads_usd", "$ / 1k leads", "usd"),
    ("errors", "Errors", "int"),
]


def _fmt(v, kind: str) -> str:
    if v is None:
        return "–"
    return {"pct": f"{v * 100:.1f}%", "ms": f"{v:,} ms", "usd": f"${v:.3f}", "int": str(v)}[kind]


def summary_markdown(results: dict[str, dict]) -> str:
    engines = list(results)
    head = "| Metric | " + " | ".join(f"`{e}`" for e in engines) + " |"
    sep = "|---|" + "---|" * len(engines)
    lines = [head, sep]
    for key, label, kind in METRIC_LABELS:
        cells = []
        for e in engines:
            m = results[e].get("metrics")
            cells.append(_fmt(m.get(key), kind) if m else results[e].get("status", "not run"))
        lines.append(f"| {label} | " + " | ".join(cells) + " |")
    return "\n".join(lines)


def check_gate(engine: str, m: dict) -> list[str]:
    if not THRESHOLDS.exists():
        return []
    th = json.loads(THRESHOLDS.read_text(encoding="utf-8")).get(engine, {})
    problems = []
    for key, rule in th.items():
        v = m.get(key)
        if v is None:
            problems.append(f"{key}: missing")
        elif "min" in rule and v < rule["min"]:
            problems.append(f"{key}: {v} < min {rule['min']}")
        elif "max" in rule and v > rule["max"]:
            problems.append(f"{key}: {v} > max {rule['max']}")
    return problems


def engine_available(engine: str, s: Settings) -> str | None:
    """None if runnable, else the reason it is skipped."""
    if engine == "router":
        primary = s.router_primary or (f"gemini:{s.gemini_model}" if s.gemini_api_key else "anthropic:claude-haiku-5-5")
        return None if llm.provider_ready(primary, s) else "not run (router primary lacks credentials)"
    if not llm.provider_ready(engine, s):
        return "not run (no GEMINI_API_KEY)" if engine.startswith("gemini") else "not run (no Claude credentials)"
    return None


async def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--engines", default="rules")
    ap.add_argument("--limit", type=int, default=0, help="only the first N rows (smoke test)")
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--rpm", type=int, default=0, help="max requests per minute per engine (0 = no limit)")
    ap.add_argument("--gate", action="store_true", help="fail if thresholds.json is not met")
    ap.add_argument("--tag", default="", help="only rows with this tag")
    ap.add_argument("--set", default="golden", choices=["golden", "holdout"],
                    help="holdout = 48 cases written before the rules were tuned, never used for tuning")
    ap.add_argument("--rescore", action="store_true",
                    help="re-score saved predictions in evals/results/ against the current labels (no model calls)")
    args = ap.parse_args(argv)

    base = load_settings()
    s = replace(base, clinic=Settings().clinic)  # labels assume the default clinic's service list
    rows = load_golden(ROOT / f"{args.set}.jsonl")
    if args.tag:
        rows = [r for r in rows if args.tag in r.get("tags", [])]
    if args.limit:
        rows = rows[: args.limit]

    RESULTS.mkdir(exist_ok=True)
    results: dict[str, dict] = {}
    exit_code = 0
    for engine in [x.strip() for x in args.engines.split(",") if x.strip()]:
        safe = engine.replace(":", "_").replace("/", "_") + ("" if args.set == "golden" else f".{args.set}")
        saved = RESULTS / f"{safe}.json"
        skip = None if args.rescore and saved.exists() else engine_available(engine, s)
        if skip:
            print(f"[{engine}] {skip}")
            results[engine] = {"status": skip}
            continue
        t0 = time.perf_counter()
        if args.rescore:
            if not saved.exists():
                print(f"[{engine}] no saved predictions to re-score")
                results[engine] = {"status": "not run"}
                continue
            preds = json.loads(saved.read_text(encoding="utf-8"))["predictions"]
        else:
            preds = await run_engine(engine, rows, s, 1 if engine == "rules" else args.concurrency,
                                     0 if engine == "rules" else args.rpm)
        if engine != "rules" and preds and all("error" in p for p in preds.values()):
            first = next(iter(preds.values()))["error"]
            print(f"[{engine}] every call failed ({first}); not scoring")
            results[engine] = {"status": "failed: " + first[:60]}
            continue
        m = score(rows, preds)
        fails = failures(rows, preds)
        results[engine] = {"metrics": m}
        saved.write_text(json.dumps(
            {"engine": engine, "golden_rows": len(rows), "metrics": m, "failures": fails,
             "predictions": preds}, indent=1, ensure_ascii=False), encoding="utf-8")
        print(f"[{engine}] {len(rows)} rows in {time.perf_counter() - t0:.1f}s — "
              + ", ".join(f"{k}={v}" for k, v in m.items() if k in dict((a, 1) for a, _, _ in METRIC_LABELS)))
        if args.gate:
            problems = check_gate(engine if args.set == "golden" else f"{engine}@{args.set}", m)
            for pr in problems:
                print(f"  GATE FAIL [{engine}] {pr}")
            exit_code |= 1 if problems else 0

    md = summary_markdown(results)
    if not (args.limit or args.tag):
        (RESULTS / f"summary.{args.set}.md").write_text(
            f"{args.set} set: {len(rows)} labelled enquiries (evals/{args.set}.jsonl)\n\n{md}\n", encoding="utf-8")
    print("\n" + md)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
