import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from app import (CATALOG, LocalContext, handle, run_benchmark, summarise,
                 triage, UI_HTML)

def test_first_solve_stores_fix():
    ctx = LocalContext()
    out = handle(ctx, "Customer locked out, password reset loop")
    assert out["source"] == "solved-and-stored" and "session cookie" in out["fix"]

def test_second_agent_reuses_shared_memory():
    ctx = LocalContext()
    handle(ctx, "Invoice PDF blank for a big account")
    out = handle(ctx, "Invoice pdf blank again on the same plan")
    assert out["source"] == "shared-memory"

def test_paraphrased_repeat_hits():
    ctx = LocalContext()
    handle(ctx, "Webhook 401 signature errors after deploy")
    out = handle(ctx, "Signature mismatch, webhook returns 401")
    assert out["source"] == "shared-memory"
    assert out["matched_title"] == "webhook 401 signature"

def test_unknown_escalates():
    ctx = LocalContext()
    assert handle(ctx, "Quantum flux capacitor humming")["source"] == "escalate"

def test_audit_trace_recorded():
    ctx = LocalContext()
    handle(ctx, "Webhook 401 signature errors")
    hits = ctx.search("audit webhook")
    assert any(h["kind"] == "decision-trace" for h in hits)

def test_audit_trace_never_answered_as_fix():
    ctx = LocalContext()
    handle(ctx, "Invoice PDF blank")
    # Even though a trace mentions the invoice, the answer must be the fix.
    out = handle(ctx, "Invoice PDF blank again")
    assert out["source"] == "shared-memory" and "v2 template" in out["fix"]

def test_trace_has_why_and_hash():
    ctx = LocalContext()
    out = handle(ctx, "Export CSV truncated at the limit")
    trace = out["audit"]
    assert trace["why"] and len(trace["ticket_sha256"]) == 12
    assert trace["source"] == out["source"]

def test_empty_and_whitespace_ticket_escalates():
    ctx = LocalContext()
    assert handle(ctx, "")["source"] == "escalate"
    assert handle(ctx, "   ")["source"] == "escalate"

def test_case_and_punctuation_insensitive():
    ctx = LocalContext()
    handle(ctx, "PASSWORD RESET LOOP!!!")
    out = handle(ctx, "password... reset... loop?")
    assert out["source"] == "shared-memory"

def test_unrelated_ticket_does_not_false_hit():
    ctx = LocalContext()
    handle(ctx, "Invoice PDF blank for a big account")
    out = handle(ctx, "Mobile app crash on upload")
    # Different problem: must solve its own fix, not reuse the invoice fix.
    assert out["matched_title"] == "mobile app crash upload"

def test_hit_sends_fewer_tokens_than_baseline():
    ctx = LocalContext()
    handle(ctx, "API rate limit 429 during sync")
    out = handle(ctx, "API rate limit 429 again")
    assert out["source"] == "shared-memory"
    assert out["tokens_sent"] < out["baseline_tokens"]

def test_triage_category_and_urgency():
    assert triage("webhook 401 signature")["urgency"] == "high"
    assert triage("invoice pdf blank")["category"] == "billing"

def test_catalogue_size_and_unique_titles():
    titles = [t for t, _, _ in CATALOG]
    assert len(CATALOG) >= 20 and len(set(titles)) == len(titles)

def test_benchmark_accuracy_and_metrics():
    summary = run_benchmark()
    assert summary["accuracy_pct"] >= 90, summary
    assert summary["tokens_saved_pct"] > 0
    assert summary["shared_memory_hits"] >= 4

def test_summarise_empty():
    s = summarise([])
    assert s["tickets"] == 0 and s["hit_rate_pct"] == 0.0

def test_ui_has_three_agents_and_metrics():
    for needle in ("Triage", "Resolver", "Auditor", "shared-memory hit rate",
                   "Run demo sequence"):
        assert needle in UI_HTML

if __name__ == "__main__":
    passed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn(); passed += 1; print("PASS", name)
    print(f"{passed} tests PASS")
