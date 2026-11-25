# Week 6: Monitoring (Langfuse) and Caching (Redis)

## What Week 6 adds

| Component | Purpose | Where |
|---|---|---|
| **Langfuse** (local, `localhost:3000`) | Traces every `/ask` request: one **trace** per request, one **span** per stage (embedding, search, prompt, generation) with duration, input and output | `src/services/langfuse/`, wired into `src/routers/ask.py` |
| **Redis** | Exact-match response cache: the same request returns the stored answer and skips embedding, search and the LLM | `src/services/cache/` (`client.py`, `factory.py`) |

Both degrade gracefully: if Langfuse has no keys or Redis is down, `/ask` still works, just without tracing or caching.

**Request flow:**
```
/ask → Redis lookup ── hit ──► return stored answer
                    └─ miss ─► embed → search → prompt → generate → citation filter
                               → build response → end trace → store in Redis (only if cited) → return
```

---

## Setup notes (what tripped me up)

- **Never run `docker compose down -v`** (the course README suggests it). `-v` deletes the volumes: the Postgres papers, the re-parsed PDFs and the OpenSearch chunks.
- **Carrying my work forward:** `git switch -c my-week6 week6.0`, then `git cherry-pick week5.0..my-week5`.
  - `src/routers/ask.py` conflicted, because the course added tracing and caching to the same function as my citation filter. Resolution: take the course's Week 6 file and re-add my 3 pieces (`import re`, `CITATION`, the filter after generation).
  - `README.md` conflicted. Resolution: my section on top, then the course's Week 6 README.
- **Langfuse keys:** create a project in the local UI → Settings → API Keys, then add them to `.env`:
  ```
  LANGFUSE__PUBLIC_KEY=pk-lf-...
  LANGFUSE__SECRET_KEY=sk-lf-...
  LANGFUSE__HOST=http://langfuse:3000   # Docker service name, NOT localhost
  ```
  Then `docker compose up -d --force-recreate api` so the container reads the new `.env`.
- **zsh:** pasted commands with `# comments` fail. Fixed with `setopt interactivecomments` in `~/.zshrc`.
- The API runs **4 worker processes**, so each startup log line appears 4 times. That's normal.

---

## Changes I made

### 1. Citation filter merged into the Week 6 `/ask`
- The filter now runs **after generation and before the response is built and cached**, so the cache stores the **filtered** sources.
- `sources` is still a **subset of retrieved** papers. An invented citation never becomes a source.

### 2. Only cache answers that cite a paper
```python
if cache_client and response.sources:
    await cache_client.store_response(request, response)
```
- **Why:** an exact-match cache serves the same answer to every user for `ttl_hours`. Without this rule, one hallucination (for example, the biryani recipes) would be cached and **spread to everyone**.
- **Limit:** this reduces the risk; it doesn't remove it. A cited answer can still be wrong (the U3 "weight loss" → *Weight Space Programming* case had a valid citation).

### 3. Redis calls no longer block the event loop
- **Bug:** `CacheClient` used the **sync** `redis` client inside `async def` methods. Every `get`/`set` blocked the whole API worker. Under load, or when Redis is slow, every request on that worker waits.
- **Fix:**
  - `client.py`: `import redis.asyncio as redis`, plus `await self.redis.get(...)` and `await self.redis.set(...)`.
  - `factory.py`: a short-lived **sync** client does the startup `ping()` (the factory is called from sync code), then it returns a **`redis.asyncio`** client with the same settings.
  - The course already set `socket_timeout` and `socket_connect_timeout`, so a down Redis fails fast instead of hanging.
- **Mistake to remember:** if `client.py` awaits but the factory still passes a sync client, every cache call fails, the `try/except` swallows it, and caching **silently stops working**.

---

## Findings (gaps in the course code)

| # | Finding | Impact | Status |
|---|---|---|---|
| 1 | **Langfuse fails silently.** With missing keys the only sign is an INFO log, `Langfuse tracing disabled or missing credentials` | You think you're observing the system when you're not | Open. Should be a WARNING, or fail startup when tracing is expected |
| 2 | **Traces show 0 tokens and $0.** Ollama returns `prompt_eval_count` and `eval_count`, but `end_generation` only receives the answer text | No visibility into tokens, the main driver of latency and cost | Open. Pass usage to the generation span |
| 3 | **Cache hits aren't timed.** `return cached_response` happens before `end_request`, so the trace has no duration (confirmed: the trace at 13:37:47 matched a `Cache hit` log line) | Dashboards miss the fastest requests, so latency stats are skewed | Open |
| 4 | **`/stream` caches unfiltered sources.** It stores the full retrieved list, and it sends sources before the answer exists | A later cache hit shows unrelated papers | Open (known gap) |
| 5 | **Cache key has no version.** It contains query, model, top_k, use_hybrid and categories, but not the prompt version, index state or code version | After changing the prompt or indexing new papers, stale answers are served until the TTL expires | Open. Use a key prefix like `exact_cache:v2:` and bump it on changes |
| 6 | **The cache breaks the eval.** Runs 2 and 3 of the same question return the stored answer, so the eval would show 0% model variation | Eval results become meaningless | Open. Add a `use_cache=false` bypass for evals; until then, run `redis-cli FLUSHDB` before each eval |
| 7 | **Blocking Redis calls in async code** | Latency and availability under load | ✅ Fixed (change 3) |
| 8 | **Cache stored uncited, possibly hallucinated answers** | Wrong answers spread to all users | ✅ Fixed (change 2) |
| 9 | **Ungrounded answers.** "What are use of transformer in LLM" got a ~450-word generic essay: 3 chunks sent, no citations, and factual errors (LLM = "Language Modeling", "the Transformer does tokenization", "the Transformer is lightweight") | Looks authoritative, but it's from the model's memory, not the papers, and partly wrong | Mitigated: `sources: []`, not cached. Real fix: Week 7 guardrail and document grading |
| 10 | **Length limit not enforced.** The prompt asks for 200–300 words (and contradicts itself), the answer was ~450 words | More output tokens means a longer generation span (15 s) | Open: set `num_predict` (max tokens) in the Ollama call; fix the prompt contradiction |
| 11 | **The traced prompt may not be the real prompt.** The `prompt` span builds a prompt, but `generate_rag_answer(query, chunks)` builds its own inside the Ollama client | The trace can show a different prompt from what the model received | Open: pass the built prompt to the client, or trace the client's prompt |

---

## Measurements

| What | Result |
|---|---|
| `/ask` end-to-end latency (CPU Mac, llama3.2:1b, 4 API workers) | **~21 s** per uncached request (two traces: 20.72 s and 21.01 s) |
| Cache: cited question asked twice | Stored at 05:44:30 UTC, **hit** at 05:44:45. Second response near-instant |
| Cache: biryani asked twice | Both full time. **Not cached** (no citations, as intended) |
| Span breakdown, "What are use of transformer in LLM" (16.02 s total) | **Prediction:** generation ≈ 12 s, embedding ≈ 3 s. **Actual:** generation **15.15 s (95%)**, embedding 0.84 s (5%), search 0.03 s (0.2%), prompt ~0 s. Ranking right; embedding overestimated, generation underestimated |
| Request-to-request variation | 16–21 s across **different** questions. The difference is in generation (answer length). Can't confirm token counts yet (finding 2) |

**Takeaway:** search is 0.03 s of 16 s. A cache in front of OpenSearch would save about 0.2%. Generation is the bottleneck, so the levers are fewer output tokens (`num_predict`), a faster model or GPU, response caching, and streaming for time to first token.

**Note on the 150–400× claim:** that's per **hit**. The real benefit depends on the **hit rate**, and p95 doesn't improve for new questions.

---

## Test plan and results

| Test | Prediction | Result |
|---|---|---|
| Cited question twice | 2nd is a fast hit, with a "Stored response" then "Cache hit" log | ✅ Pass |
| Uncited (biryani) twice | Both slow, nothing stored | ✅ Pass (both slow) |
| Redis stopped, new question | Still answers, with an `Error checking cache` warning, no hang | _TODO_ |
| Langfuse trace visible per request | Yes, once keys and host are set | ✅ Pass (after the fix) |
| `response.sources` rule deployed in the container | `docker exec rag-api grep -n "response.sources" /app/src/routers/ask.py` | _TODO: confirm (a hit returned `sources: []` once, which shouldn't happen)_ |

---

## Next

- [ ] Confirm the cache-quality rule is in the running container, and resolve the `sources: []` hit
- [ ] Set `num_predict` and measure generation time before and after in Langfuse
- [ ] Run the Redis-down test
- [ ] Add a `use_cache` bypass to `AskRequest` and use it in the eval; re-run the eval
- [ ] Pass token usage to `end_generation` (finding 2)
- [ ] Trace cache hits (call `end_request` before `return cached_response`)
- [ ] Week 7: LangGraph agentic RAG (guardrail, document grading, query rewriting), the proper fix for off-topic hallucinations