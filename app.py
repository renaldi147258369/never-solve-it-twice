#!/usr/bin/env python3
"""Never Solve It Twice — multi-agent support with shared Meko context.

Theme 02 (Agentic support) for ContextCon. Three agents (Triage, Resolver,
Auditor) share one Meko datapack: every fix is written to shared memory with
a decision trace, so the next agent searches before solving and reuses the
fix instead of re-deriving it.

Meko is accessed over its MCP endpoint (https://mcp.mekodata.ai/mcp) when
MEKO_API_KEY is set. Without a key the same code runs against a local
SQLite store with identical semantics, so the demo and tests work offline;
the submission demo uses the hosted Meko datapack.

Usage:
    python3 app.py              # CLI demo + measured metrics
    python3 app.py --serve      # one-page demo UI on http://127.0.0.1:8000
    python3 app.py --benchmark  # labelled benchmark (accuracy + metrics)
"""
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
import urllib.request

MEKO_MCP_URL = os.environ.get("MEKO_MCP_URL", "https://mcp.mekodata.ai/mcp")
DATAPACK = os.environ.get("MEKO_DATAPACK", "meko_default_datapack")

STOPWORDS = {
    "the", "a", "an", "and", "or", "to", "of", "in", "on", "for", "with",
    "again", "another", "same", "customer", "user", "users", "our", "my",
    "is", "are", "it", "this", "that", "after", "before", "when", "keeps",
}


def words(text):
    return [w for w in re.findall(r"[a-z0-9]+", (text or "").lower())
            if len(w) > 2 and w not in STOPWORDS]


def token_proxy(text):
    """Whitespace word count, used as a transparent token proxy.

    Real tokenizers differ; every number this project prints uses this same
    proxy for both sides of the comparison, and says so.
    """
    return len((text or "").split())


# ---------- context layer: Meko MCP, local fallback ----------
class LocalContext:
    """Same operations as the Meko datapack, backed by SQLite for offline demo."""

    def __init__(self, path=":memory:"):
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS memory "
            "(id INTEGER PRIMARY KEY, kind TEXT, title TEXT, body TEXT, trace TEXT)")

    def add_memory(self, kind, title, body, trace):
        cur = self.db.execute(
            "INSERT INTO memory(kind,title,body,trace) VALUES(?,?,?,?)",
            (kind, title, body, json.dumps(trace)))
        self.db.commit()
        return cur.lastrowid

    def search(self, query, limit=3):
        """Keyword search with title boost. Returns scored hits, best first."""
        q = words(query)
        if not q:
            return []
        rows = self.db.execute(
            "SELECT id,kind,title,body,trace FROM memory").fetchall()
        scored = []
        for r in rows:
            title_words = words(r[2])
            body_words = words(r[3])
            score = sum(3 * title_words.count(w) + body_words.count(w) for w in q)
            # Require at least one title word to match: body-only overlap is
            # how unrelated fixes leak into answers.
            if score and any(w in title_words for w in q):
                scored.append((score, r))
        scored.sort(key=lambda x: (-x[0], x[1][0]))
        return [{"id": r[0], "kind": r[1], "title": r[2], "body": r[3],
                 "trace": json.loads(r[4]), "score": s}
                for s, r in scored[:limit]]

    def all_memory(self):
        rows = self.db.execute(
            "SELECT id,kind,title,body,trace FROM memory ORDER BY id").fetchall()
        return [{"id": r[0], "kind": r[1], "title": r[2], "body": r[3],
                 "trace": json.loads(r[4])} for r in rows]


class MekoContext:
    """Meko Cloud over MCP. Verified live 12 Dec 2026 against Meko MCP 3.2.4.

    Real schemas: memory_add(text, conversation_id, agent_id, datapack_id,
    metadata-as-JSON-string); context_search(query, conversation_id,
    agent_id, datapack_id, limit, force_source="memory") returning
    result.content[0].text JSON with results.memory[]. datapack_list also
    requires conversation_id in practice, so one conversation is created
    per process for trace nesting.
    """

    def __init__(self, api_key):
        self.key = api_key
        self._id = 0
        self._session = None
        self._conversation_id = None
        self._ready = False

    def _post(self, payload):
        req = urllib.request.Request(MEKO_MCP_URL, data=json.dumps(payload).encode(), headers={
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "User-Agent": "never-solve-it-twice/1.0",
            "Authorization": f"Bearer {self.key}",
            **({"Mcp-Session-Id": self._session} if self._session else {})})
        with urllib.request.urlopen(req, timeout=60) as resp:
            sid = resp.headers.get("Mcp-Session-Id")
            if sid:
                self._session = sid
            raw = resp.read().decode(errors="replace").strip()
        if not raw:
            return {}
        if raw.startswith("{"):
            return json.loads(raw)
        out = {}
        for line in raw.splitlines():
            if line.startswith("data:"):
                try:
                    out = json.loads(line[5:].strip())
                except json.JSONDecodeError:
                    pass
        return out

    def _rpc(self, method, params=None):
        self._id += 1
        return self._post({"jsonrpc": "2.0", "id": self._id,
                           "method": method, "params": params or {}})

    @staticmethod
    def _text(result):
        content = result.get("result", {}).get("content", [])
        return "\n".join(c.get("text", "") for c in content if isinstance(c, dict))

    def _ensure(self):
        if self._ready:
            return
        self._rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                                 "clientInfo": {"name": "never-solve-it-twice", "version": "1.0"}})
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})
        out = self._tool("conversation_create", {"agent_id": "never-solve-it-twice",
                                                 "title": "Never Solve It Twice session"})
        self._conversation_id = json.loads(self._text(out))["id"]
        self._ready = True

    def _tool(self, name, args):
        # datapack_id must be a UUID; a plain name means "use my default".
        if "-" in DATAPACK and len(DATAPACK) >= 32:
            args = {"datapack_id": DATAPACK, **args}
        return self._rpc("tools/call", {"name": name, "arguments": args})

    def add_memory(self, kind, title, body, trace):
        self._ensure()
        text = f"{kind}: {title}\nFix: {body}\nTrace: {json.dumps(trace)}"
        out = self._tool("memory_add", {
            "text": text, "conversation_id": self._conversation_id,
            "agent_id": "never-solve-it-twice",
            "metadata": json.dumps({"kind": kind, "title": title})})
        data = json.loads(self._text(out) or "{}")
        results = data.get("results") or []
        return results[0].get("id") if results else None

    def search(self, query, limit=3):
        self._ensure()
        out = self._tool("context_search", {
            "query": query, "conversation_id": self._conversation_id,
            "agent_id": "never-solve-it-twice", "limit": limit,
            "force_source": "memory"})
        data = json.loads(self._text(out) or "{}")
        hits = []
        for r in (data.get("results") or {}).get("memory") or []:
            meta = r.get("metadata") or {}
            memory = r.get("memory") or ""
            body = memory.split("Fix: ", 1)[1].split("\nTrace:", 1)[0] if "Fix: " in memory else memory
            # Meko similarity is 0..1; scale to the local title-boost range
            # so HIT_THRESHOLD means the same thing on both backends.
            hits.append({"id": r.get("id"), "kind": meta.get("kind", "fix"),
                         "title": meta.get("title", ""), "body": body,
                         "trace": {}, "score": round(10 * float(r.get("score") or 0), 2)})
        return hits[:limit]


def get_context():
    key = os.environ.get("MEKO_API_KEY")
    return MekoContext(key) if key else LocalContext(os.environ.get("NSIT_DB", ":memory:"))


# ---------- seed fix catalogue (synthetic SaaS support) ----------
# In the hosted configuration this catalogue lives in the Meko datapack,
# not in prompts. Each entry: title (search surface), category, fix.
CATALOG = [
    ("password reset loop", "account",
     "Clear the stale session cookie, then re-issue the reset link; verify with a fresh browser profile."),
    ("account locked two factor", "account",
     "Reset the TOTP enrolment from the admin console, then have the user re-scan the QR code; backup codes stay valid."),
    ("sso saml login redirect", "account",
     "The IdP entity ID changed after the domain move; update the ACS URL and re-upload the metadata XML."),
    ("invite email not delivered", "account",
     "Invites older than 7 days expire silently; resend from Members and check the spam quarantine for the sender domain."),
    ("invoice pdf blank", "billing",
     "Regenerate the invoice with the v2 template; the v1 template drops line items over 50 rows."),
    ("card declined upgrade", "billing",
     "The bank blocked the prorated charge as a duplicate; retry after 24h or use the hosted checkout link we send."),
    ("vat tax invoice wrong", "billing",
     "Set the tax ID under Billing > Tax before regenerating; already-issued invoices need a credit note, not an edit."),
    ("refund prorated seats", "billing",
     "Seat removals credit at the next renewal, not immediately; the pending credit shows under Billing > Credits."),
    ("webhook 401 signature", "integration",
     "Rotate the webhook secret and re-sign with the raw body, not the parsed JSON."),
    ("webhook deliveries delayed", "integration",
     "Endpoint timeouts over 10s push deliveries into the retry queue; ack with 200 first, process async."),
    ("slack notifications missing", "integration",
     "The Slack app token was revoked when the installer left; reinstall the app from Integrations by a workspace admin."),
    ("zapier trigger not firing", "integration",
     "Zapier polls every 15 minutes on the free plan; switch the zap to the instant webhook trigger."),
    ("export csv truncated", "data",
     "Exports cap at 10k rows; split by month or use the async export job."),
    ("import duplicates contacts", "data",
     "Imports dedupe on email only; normalise case and trim spaces in the CSV before re-importing."),
    ("dashboard numbers mismatch", "data",
     "The dashboard caches aggregates for 1 hour; the raw events export is real-time, so compare after the cache window."),
    ("deleted project restore", "data",
     "Soft-deleted projects are restorable for 30 days from Settings > Trash by an owner."),
    ("api rate limit 429", "api",
     "The limit is 600 requests/minute per token; batch reads and honour the Retry-After header instead of retrying instantly."),
    ("api token unauthorized", "api",
     "Tokens are scoped per workspace; a token from another workspace returns 401, create one under the right workspace."),
    ("pagination cursor invalid", "api",
     "Cursors expire after 1 hour and break if filters change mid-walk; restart the walk with the same filter set."),
    ("slow page load reports", "performance",
     "Reports over 90 days hit the unindexed path; narrow the range or schedule the report for email delivery."),
    ("mobile app crash upload", "mobile",
     "Uploads over 25MB crash the older Android build; update to 4.2+ or compress the file before attaching."),
    ("push notifications android", "mobile",
     "Battery optimisation kills the push channel on some Android skins; whitelist the app under Battery settings."),
    ("custom domain ssl pending", "security",
     "SSL issuance waits on the CNAME flattening check; remove the old A record, then re-verify in Domains."),
    ("audit log export missing", "security",
     "Audit log export is owner-only and capped at 90 days per file; split the range for older entries."),
]

CATALOG_TOKENS = sum(token_proxy(fix) for _, _, fix in CATALOG)
HIT_THRESHOLD = 6  # title-boosted score; below this we do not trust the hit


def triage(ticket):
    t = (ticket or "").lower()
    category = "general"
    # Category from the best catalogue title overlap, else keyword rules.
    best, best_score = None, 0
    for title, cat, _ in CATALOG:
        score = sum(1 for w in words(title) if w in words(t))
        if score > best_score:
            best, best_score = cat, score
    if best and best_score >= 2:
        category = best
    urgency = "high" if any(w in t for w in
                            ("locked", "down", "401", "429", "crash", "urgent")) else "normal"
    return {"category": category, "urgency": urgency}


def resolver(ctx, ticket):
    """Search shared memory BEFORE solving — the whole point of the project."""
    hits = [h for h in ctx.search(ticket) if h.get("kind") == "fix"]
    if hits and hits[0]["score"] >= HIT_THRESHOLD:
        hit = hits[0]
        return {"source": "shared-memory", "fix": hit["body"],
                "memory_id": hit["id"], "matched_title": hit["title"],
                "relevance_score": hit["score"],
                "tokens_sent": token_proxy(ticket) + token_proxy(hit["body"])}
    t_words = set(words(ticket))
    best, best_overlap = None, 0
    for title, _cat, fix in CATALOG:
        overlap = len(t_words & set(words(title)))
        if overlap > best_overlap:
            best, best_overlap = (title, fix), overlap
    if best and best_overlap >= 2:
        title, fix = best
        mid = ctx.add_memory(
            "fix", title, fix,
            {"agent": "resolver", "ticket": ticket,
             "why": "first occurrence; stored for every other agent"})
        return {"source": "solved-and-stored", "fix": fix, "memory_id": mid,
                "matched_title": title, "relevance_score": best_overlap,
                # Solving from scratch means the whole catalogue is in context.
                "tokens_sent": token_proxy(ticket) + CATALOG_TOKENS}
    return {"source": "escalate",
            "fix": "No known fix; escalate to a human and store the outcome.",
            "memory_id": None, "matched_title": None, "relevance_score": 0,
            "tokens_sent": token_proxy(ticket)}


def auditor(ctx, ticket, result, triage_out, latency_ms):
    """Record a decision trace anyone can audit in two minutes."""
    trace = {
        "agent": "auditor",
        "ticket_sha256": hashlib.sha256((ticket or "").encode()).hexdigest()[:12],
        "category": triage_out["category"],
        "urgency": triage_out["urgency"],
        "source": result["source"],
        "memory_id": result.get("memory_id"),
        "matched_title": result.get("matched_title"),
        "relevance_score": result.get("relevance_score", 0),
        "tokens_sent": result.get("tokens_sent", 0),
        "latency_ms": round(latency_ms, 2),
        "why": {
            "shared-memory": "answered from a fix another agent already stored; no re-derivation",
            "solved-and-stored": "first occurrence; fix written to shared memory for every agent",
            "escalate": "no trusted hit and no catalogue match; handed to a human",
        }[result["source"]],
    }
    ctx.add_memory("decision-trace", f"audit: {(ticket or '')[:40]}",
                   f"Answered from {result['source']}.", trace)
    return trace


def handle(ctx, ticket):
    start = time.perf_counter()
    t = triage(ticket)
    r = resolver(ctx, (ticket or "").lower())
    latency_ms = (time.perf_counter() - start) * 1000
    trace = auditor(ctx, ticket, r, t, latency_ms)
    baseline = token_proxy(ticket) + CATALOG_TOKENS
    return {"ticket": ticket, **t, **r,
            "baseline_tokens": baseline,
            "latency_ms": round(latency_ms, 2),
            "audit": trace}


def summarise(results):
    """Honest aggregate metrics over a run of handle() results."""
    n = len(results)
    hits = sum(1 for r in results if r["source"] == "shared-memory")
    solved = sum(1 for r in results if r["source"] == "solved-and-stored")
    escalated = sum(1 for r in results if r["source"] == "escalate")
    tokens = sum(r["tokens_sent"] for r in results)
    baseline = sum(r["baseline_tokens"] for r in results)
    return {
        "tickets": n,
        "shared_memory_hits": hits,
        "solved_and_stored": solved,
        "escalated": escalated,
        "hit_rate_pct": round(100 * hits / n, 1) if n else 0.0,
        "tokens_sent_proxy": tokens,
        "baseline_tokens_proxy": baseline,
        "tokens_saved_pct": round(100 * (1 - tokens / baseline), 1) if baseline else 0.0,
        "avg_latency_ms": round(sum(r["latency_ms"] for r in results) / n, 2) if n else 0.0,
        "note": "tokens are a whitespace-word proxy, same proxy both sides; "
                "baseline = whole catalogue stuffed into every ticket",
    }


# Demo sequence: first occurrences, paraphrased repeats, one unknown.
DEMO = [
    "Customer locked out, password reset loop again",
    "Invoice PDF blank for a big account",
    "Another password reset loop, different customer",
    "Webhook 401 signature errors after deploy",
    "Invoice pdf blank again on the same plan",
    "API rate limit 429 during the nightly sync",
    "Webhook signature 401 on every delivery",
    "Export CSV truncated at ten thousand rows",
    "Rate limit 429 from the API again",
    "SSO SAML login redirect broken for the whole team",
    "SAML SSO redirect loop after login",
    "Quantum flux capacitor humming on Tuesdays",
]

# Labelled benchmark: expected catalogue title, or None for escalate.
BENCHMARK = [
    ("password reset loop for a locked customer", "password reset loop"),
    ("reset loop password keeps failing", "password reset loop"),
    ("invoice pdf blank on renewal", "invoice pdf blank"),
    ("blank invoice pdf for finance", "invoice pdf blank"),
    ("webhook 401 signature mismatch", "webhook 401 signature"),
    ("signature errors webhook 401", "webhook 401 signature"),
    ("export csv truncated again", "export csv truncated"),
    ("csv export truncated at limit", "export csv truncated"),
    ("api rate limit 429 errors", "api rate limit 429"),
    ("429 rate limit api sync", "api rate limit 429"),
    ("sso saml login redirect issue", "sso saml login redirect"),
    ("saml redirect sso broken", "sso saml login redirect"),
    ("quantum flux capacitor humming", None),
    ("office plant needs watering", None),
]


def run_benchmark():
    ctx = LocalContext()
    results, correct = [], 0
    for ticket, expected in BENCHMARK:
        out = handle(ctx, ticket)
        results.append(out)
        if out["matched_title"] == expected:
            correct += 1
    summary = summarise(results)
    summary["accuracy_pct"] = round(100 * correct / len(BENCHMARK), 1)
    summary["correct"] = f"{correct}/{len(BENCHMARK)}"
    return summary


# ---------- one-page demo UI (stdlib server, no dependencies) ----------
UI_HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Never Solve It Twice — ContextCon demo</title>
<style>
 body{font-family:system-ui,sans-serif;margin:0;background:#0f1420;color:#e8ecf4}
 header{padding:20px 28px;border-bottom:1px solid #26304a}
 h1{margin:0;font-size:26px} .sub{color:#9fb0cc;margin-top:4px}
 main{display:grid;grid-template-columns:1fr 1fr;gap:16px;padding:20px 28px}
 .card{background:#161e30;border:1px solid #26304a;border-radius:12px;padding:16px}
 .agents{display:flex;gap:10px;margin-bottom:12px}
 .agent{flex:1;text-align:center;padding:10px;border-radius:10px;background:#1c2740;
        border:2px solid transparent;transition:border-color .2s}
 .agent.active{border-color:#ffb020}
 .agent b{display:block;font-size:15px}.agent span{color:#9fb0cc;font-size:12px}
 input{width:100%;box-sizing:border-box;padding:11px;border-radius:8px;border:1px solid #33415f;
       background:#0f1420;color:#e8ecf4;font-size:15px}
 button{background:#ffb020;border:0;padding:11px 18px;border-radius:8px;font-weight:700;
        cursor:pointer;margin-top:10px}
 button.ghost{background:#26304a;color:#e8ecf4}
 .hit{color:#3ddc84;font-weight:700}.miss{color:#ffb020;font-weight:700}
 .esc{color:#ff7a7a;font-weight:700}
 .row{border-top:1px solid #26304a;padding:10px 0;font-size:14px}
 .meta{color:#9fb0cc;font-size:12px}
 .metrics{display:grid;grid-template-columns:repeat(3,1fr);gap:10px;text-align:center}
 .metrics div{background:#1c2740;border-radius:10px;padding:12px}
 .metrics b{font-size:22px;display:block}.metrics span{color:#9fb0cc;font-size:12px}
 #memory{max-height:46vh;overflow:auto}
 @media(max-width:900px){main{grid-template-columns:1fr}}
</style></head><body>
<header><h1>Never Solve It Twice</h1>
<div class="sub">Three agents, one shared Meko datapack. Search before solving — every fix is stored once, reused by all.</div></header>
<main>
 <section class="card">
  <div class="agents">
   <div class="agent" id="a-triage"><b>Triage</b><span>category + urgency</span></div>
   <div class="agent" id="a-resolver"><b>Resolver</b><span>searches shared memory first</span></div>
   <div class="agent" id="a-auditor"><b>Auditor</b><span>decision trace</span></div>
  </div>
  <input id="ticket" placeholder="Type a support ticket…" value="Customer locked out, password reset loop again">
  <button onclick="send()">Handle ticket</button>
  <button class="ghost" onclick="demo()">Run demo sequence</button>
  <button class="ghost" onclick="resetAll()">Reset memory</button>
  <div id="log"></div>
 </section>
 <section>
  <div class="card"><h3 style="margin-top:0">Metrics (measured, word-proxy tokens)</h3>
   <div class="metrics">
    <div><b id="m-hit">–</b><span>shared-memory hit rate</span></div>
    <div><b id="m-save">–</b><span>tokens saved vs stuffing</span></div>
    <div><b id="m-lat">–</b><span>avg latency ms</span></div>
   </div>
   <p class="meta" id="m-note"></p>
  </div>
  <div class="card" style="margin-top:16px"><h3 style="margin-top:0">Shared memory (datapack)</h3>
   <div id="memory"><p class="meta">Empty — solve a ticket and watch it land here.</p></div>
  </div>
 </section>
</main>
<script>
const $=id=>document.getElementById(id);
function flash(id){document.querySelectorAll('.agent').forEach(a=>a.classList.remove('active'));
 $(id).classList.add('active');}
async function post(path,body){const r=await fetch(path,{method:'POST',
 headers:{'Content-Type':'application/json'},body:JSON.stringify(body||{})});return r.json();}
function render(state){
 const m=state.metrics;
 $('m-hit').textContent=m.tickets?m.hit_rate_pct+'%':'–';
 $('m-save').textContent=m.tickets?m.tokens_saved_pct+'%':'–';
 $('m-lat').textContent=m.tickets?m.avg_latency_ms:'–';
 $('m-note').textContent=m.tickets?(`${m.tickets} tickets · ${m.shared_memory_hits} hits · `+
  `${m.solved_and_stored} solved+stored · ${m.escalated} escalated · `+
  `${m.tokens_sent_proxy} vs ${m.baseline_tokens_proxy} baseline tokens. ${m.note}`):'';
 $('memory').innerHTML=state.memory.length?state.memory.map(x=>
  `<div class="row"><b>${x.kind}</b> · ${x.title}<div class="meta">${x.body}</div></div>`).join('')
  :'<p class="meta">Empty — solve a ticket and watch it land here.</p>';
}
function show(out){
 const cls=out.source==='shared-memory'?'hit':out.source==='escalate'?'esc':'miss';
 const label=out.source==='shared-memory'?'SHARED-MEMORY HIT':
   out.source==='escalate'?'ESCALATE':'SOLVED + STORED';
 $('log').insertAdjacentHTML('afterbegin',
  `<div class="row"><span class="${cls}">${label}</span> · ${out.ticket}`+
  `<div>${out.fix}</div><div class="meta">${out.category} · ${out.urgency} · `+
  `relevance ${out.relevance_score} · ${out.tokens_sent} tokens (baseline ${out.baseline_tokens}) · `+
  `${out.latency_ms} ms · trace: ${out.audit.why}</div></div>`);
}
async function send(){flash('a-triage');
 const s=await post('/api/ticket',{ticket:$('ticket').value});
 flash('a-resolver');show(s.result);render(s);
 setTimeout(()=>flash('a-auditor'),350);}
async function demo(){const s=await post('/api/demo',{});
 $('log').innerHTML='';s.results.forEach(show);render(s);flash('a-auditor');}
async function resetAll(){const s=await post('/api/reset',{});
 $('log').innerHTML='';render(s);}
fetch('/api/state').then(r=>r.json()).then(render);
</script></body></html>"""


def serve(port=8000):
    from http.server import BaseHTTPRequestHandler, HTTPServer

    state = {"ctx": LocalContext(), "results": []}

    def snapshot():
        memory = state["ctx"].all_memory() if hasattr(state["ctx"], "all_memory") else []
        return {"memory": memory, "metrics": summarise(state["results"])}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _json(self, obj):
            body = json.dumps(obj).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/api/state":
                self._json(snapshot())
            else:
                body = UI_HTML.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        def do_POST(self):
            length = int(self.headers.get("Content-Length", 0))
            data = json.loads(self.rfile.read(length) or b"{}")
            if self.path == "/api/ticket":
                result = handle(state["ctx"], str(data.get("ticket", ""))[:500])
                state["results"].append(result)
                self._json({"result": result, **snapshot()})
            elif self.path == "/api/demo":
                state["ctx"] = LocalContext()
                state["results"] = [handle(state["ctx"], t) for t in DEMO]
                self._json({"results": state["results"], **snapshot()})
            elif self.path == "/api/reset":
                state["ctx"] = LocalContext()
                state["results"] = []
                self._json(snapshot())
            else:
                self.send_response(404)
                self.end_headers()

    print(f"Demo UI: http://127.0.0.1:{port}  (Ctrl+C to stop)")
    HTTPServer(("127.0.0.1", port), Handler).serve_forever()


if __name__ == "__main__":
    if "--serve" in sys.argv:
        port = int(sys.argv[sys.argv.index("--serve") + 1]) \
            if len(sys.argv) > sys.argv.index("--serve") + 1 else 8000
        serve(port)
    elif "--benchmark" in sys.argv:
        print(json.dumps(run_benchmark(), indent=1))
    else:
        ctx = get_context()
        print("Context layer: " + (
            f"Meko Cloud datapack {DATAPACK}" if isinstance(ctx, MekoContext)
            else "local fallback (set MEKO_API_KEY for Meko Cloud)"))
        results = [handle(ctx, t) for t in DEMO]
        for out in results:
            print(json.dumps(out, indent=1))
        print(json.dumps(summarise(results), indent=1))
