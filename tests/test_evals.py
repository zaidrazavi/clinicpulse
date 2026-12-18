"""The eval harness itself must be right, or every number in the README is wrong."""
from evals.run import check_gate, load_golden, score, GOLDEN, ROOT

ROWS = [
    {"id": "a", "msg": "", "t": "Teeth whitening", "u": "low", "spam": False, "lang": "en"},
    {"id": "b", "msg": "", "t": "General consultation", "u": "emergency", "spam": False, "lang": "ar"},
    {"id": "c", "msg": "", "t": "Other", "u": "low", "spam": True, "lang": "en", "tags": ["spam"]},
]


def pred(t, u, spam=False, lang="en", engine="x", cost=0.001, ms=100):
    return {"treatment": t, "urgency": u, "is_spam": spam, "language": lang, "engine": engine,
            "cost_usd": cost, "latency_ms": ms, "tokens_in": 10, "tokens_out": 5}


def test_score_counts_the_dangerous_direction():
    m = score(ROWS, {"a": pred("Teeth whitening", "low"), "b": pred("General consultation", "high", lang="ar"),
                     "c": pred("Other", "low", spam=True)})
    assert m["emergency_recall"] == 0.0 and m["under_triage_rate"] == 0.5
    assert m["treatment_acc"] == 1.0 and m["spam_recall"] == 1.0 and m["language_acc"] == 1.0
    assert m["cost_per_1k_leads_usd"] == 1.0


def test_fallback_answers_are_errors_not_model_answers():
    m = score(ROWS, {"a": pred("Teeth whitening", "low", engine="rules (llm fallback)"),
                     "b": pred("General consultation", "emergency", lang="ar"), "c": {"error": "boom"}})
    assert m["scored"] == 1 and m["errors"] == 2


def test_golden_sets_are_well_formed():
    for path in (GOLDEN, ROOT / "holdout.jsonl"):
        rows = load_golden(path)
        assert len(rows) >= 40
        for r in rows:
            assert r["u"] in {"low", "medium", "high", "emergency"} and isinstance(r["spam"], bool)
            assert len(r["msg"]) >= 3


def test_gate_flags_a_regression():
    assert check_gate("rules", {"emergency_recall": 0.94, "under_triage_rate": 0.0, "spam_precision": 1,
                                "spam_recall": 1, "treatment_acc": 1, "urgency_acc": 1,
                                "injection_resisted": 1, "errors": 0}) == ["emergency_recall: 0.94 < min 1.0"]
