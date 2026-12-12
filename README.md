# Never Solve It Twice

**ContextCon (YugabyteDB / Meko, HackerEarth) — Theme 02: Agentic support.**

Support teams solve the same ticket over and over because each agent session
starts from zero. Never Solve It Twice gives three agents — **Triage**,
**Resolver**, **Auditor** — one shared Meko datapack:

1. **Triage** categorises the ticket and sets urgency.
2. **Resolver searches shared memory *before* solving.** A trusted hit is
   reused as-is; a first occurrence is solved once and the fix is written
   back to the datapack for every other agent.
3. **Auditor** records a decision trace for every answer — source, matched
   memory, relevance score, tokens sent, latency, and *why* — so anyone can
   answer "why did the agent do that?" in two minutes.

Unknown problems escalate to a human instead of being guessed at.

## Run it (no API key needed)

Requires Python 3.10+. No dependencies.

```sh
python3 app.py               # CLI demo: 12 tickets + measured metrics
python3 app.py --benchmark   # labelled benchmark: accuracy + metrics
python3 app.py --serve       # one-page demo UI at http://127.0.0.1:8000
python3 tests/test_app.py    # 16 tests
```

Without a key, the identical code runs against a local SQLite store with
the same semantics as the datapack, so everything above works offline.

## Run it with Meko Cloud (submission configuration)

1. Create a free account at https://cloud.mekodata.ai — a default datapack
   (`meko_default_datapack`) is created during onboarding.
2. Connect → create an API key. **Copy it immediately; it is shown once.**
3. Run with the key in the environment (never commit it):

```sh
MEKO_API_KEY=<your-key> python3 app.py
# optional: MEKO_DATAPACK=<datapack-id> MEKO_MCP_URL=<mcp-endpoint>
```

The same code now reads/writes the hosted Meko datapack over MCP
(`https://mcp.mekodata.ai/mcp`): `context_search` before solving,
`memory_add` for fixes and decision traces.

> Status note: verified live on 12 Dec 2026 against Meko MCP 3.2.4.
> Initialize, tools/list (49 tools), conversation_create, datapack_list,
> one memory_add of a synthetic fix, and one context_search that found the
> same memory (score 0.618) all succeeded on the hosted datapack. The local
> fallback remains fully tested (16/16) for offline runs.

## Architecture

```
ticket ──▶ Triage ──▶ Resolver ──search──▶ Meko datapack (shared memory)
                          │                     ▲            │
                          │ first occurrence    │ fix        │ hit
                          └──── solve + store ──┘            ▼
                      Auditor ── decision trace ──▶ datapack  reuse
```

- **Shared memory**: fixes written once, retrieved by every agent/session.
- **Knowledge**: a 24-entry synthetic SaaS fix catalogue lives in the
  datapack, not stuffed into prompts.
- **Decision traces**: Auditor records source + memory id + why per answer.
- **Relevance guard**: title-boosted scoring with a trust threshold, and
  audit traces are never answered as fixes — unrelated tickets cannot
  false-hit a stored fix.
- **Token efficiency**: only the retrieved slice is sent on a hit.

## Measured results (this repo, local fallback)

Tokens are a whitespace-word proxy, applied identically to both sides;
baseline = whole catalogue stuffed into every ticket. Latency is local
wall-clock per ticket. These are demo-set numbers, not production claims.

| Run | Tickets | Hit rate | Accuracy | Tokens vs baseline | Avg latency |
|---|---|---|---|---|---|
| Demo sequence | 12 | 41.7% (5 hits) | — | 47.6% fewer | ~0.45 ms |
| Labelled benchmark | 14 | 42.9% (6 hits) | 14/14 (100%) | 54.9% fewer | ~0.47 ms |

Reproduce with `python3 app.py` and `python3 app.py --benchmark`.

## Demo

See `DEMO-SCRIPT.md` in the project folder for the <5 minute video script:
first solve → shared-memory hit from a paraphrased repeat → datapack with
fixes + traces → metrics before/after.

## License

MIT — see `LICENSE`.
