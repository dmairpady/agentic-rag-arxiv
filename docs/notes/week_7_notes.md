# Week 7: Agentic RAG with LangGraph (guardrail, grading, query rewriting)

## What Week 7 adds

The fixed pipeline (retrieve → generate) becomes an **agent** that decides at each step:

```
START → guardrail ──(score < threshold 60)──► out_of_scope ──► END
            │
         continue
            ▼
        retrieve ──(attempts ≥ max 2: fallback message, no tool call)──► END
            │
        tool call (built in code, not by the LLM)
            ▼
      tool_retrieve        (ToolNode runs the OpenSearch hybrid search)
            ▼
     grade_documents ──(routing_decision)──┬──► generate_answer ──► END
            ▲                              │
            │                              └──► rewrite_query
            └──────────────────────────────────────┘ (back to retrieve)
```

- **State** (`AgentState`): shared data every node reads and writes (messages, retrieval_attempts, guardrail_result, routing_decision, ...).
- **Context:** dependencies (OpenSearch, Ollama, Jina, settings) injected once, so nodes are plain functions.
- **Conditional edges:** where the agent decides (guardrail score, tool call or not, grader verdict).
- Endpoint: `POST /api/v1/ask-agentic`.

---

## Course bugs I found and fixed

| # | Bug | Symptom | Fix |
|---|---|---|---|
| 1 | `dependencies.py` passes `model=` to `make_agentic_rag_service`, which didn't accept it | 500 on the **first** agentic request (the dependency is built lazily, so startup looked healthy) | Added `model` to the factory, applied after `GraphConfig` is created |
| 2 | 4 nodes (guardrail, grader, rewrite, generate) call `OllamaClient.get_langchain_model()`, which **doesn't exist** at `week7.0` | Every LLM step crashed instantly and fell back silently. ADAPT was refused as "out of scope" | Added `get_langchain_model()` returning a `ChatOllama` on the same server |
| 3 | `relevant_sources` is declared, initialized and read, but **never written** by any node | `sources` was always `[]`, even for good answers | Sources = **retrieved ∩ cited**: IDs read from the tool messages, kept only if the answer cites them (the same rule as my Week 5 fix) |

**How I spotted bug 2:** the response said `score: 50/100` and the graph ran in **3 ms**. 50 is the guardrail's **fallback** value, and no real LLM call finishes in 3 ms. A plausible-looking number turned out to be a default.

---

## Design findings (open)

| Finding | Impact |
|---|---|
| The grader judges all 3 chunks as **one block** (one yes/no) | One relevant chunk lets 2 junk chunks through |
| The grader **fails open** on error (`len(context) > 50` means relevant); the guardrail **fails closed** (fallback 50 < threshold 60) | Inconsistent, implicit failure policy |
| The guardrail fallback labels a **system error** as "out of scope" | Users are told a valid question is off-topic when the system broke |
| The last `rewrite_query` is a **wasted LLM call**: retrieve then hits max attempts and gives up without using it | Several seconds added to every "not found" |
| `_extract_reasoning_steps` always ends with "Generated answer from context", even on refusal and fallback paths | Misleading, user-visible |
| `state.get("routing_decision", "generate_answer")`: the default never fires, because the key is initialized to `None` | The safe default doesn't exist |
| `chunks_used: 3` even when `retrieval_attempts: 0` | Wrong response field |
| `execution_time` is computed by the service but dropped by the response model | Latency not visible to API users |
| No Redis cache in the agent path; no conversation memory (`thread_id` but no checkpointer) | Week 6 cache doesn't apply; every request starts fresh |
| The agent uses the **Langfuse v3 SDK**, but compose runs the **v2 server** | Agent traces fail with 404, `trace_id: null`. Week 6 `/ask` tracing still works |
| The Telegram bot starts in each of the 4 API workers | With a real token: 409 conflicts (only one poller per bot is allowed) |

---

## Eval: what I added for the agent

The same golden set and the same script, now for both systems: `uv run python -m evals.run_evals --endpoint ask|agentic --runs N`

| New in the eval | Why |
|---|---|
| **Outcome** per question: answered / guardrail refusal / max-attempts fallback | The agent can refuse; the old pipeline never did |
| **False refusals** (answerable questions refused), split by node | The new risk the agent introduces |
| **Answered anyway** (unanswerable but answered, cited or not) | Stricter than "no citations": an uncited essay is still a failure |
| **Guardrail score** per question | To check whether the threshold of 60 actually separates the two kinds |
| **Hard gate:** sources the answer never cited | Guards the retrieved ∩ cited rule |
| **Latency** p50 / max | The agent makes more LLM calls |

---

## Results (agent, 1 run: directions, not final numbers)

| | Week 6 `/ask` | Week 7 agent |
|---|---|---|
| Hard gate: invented answers to unanswerable questions | failed (2/12) | **none** |
| Unanswerable fully OK | 83% | **100%** |
| Unanswerable answered anyway | n/a | 25% (U4) |
| False refusals | n/a | **0/6** |
| hit@3 | 100% | 100% |
| Cites expected paper | 11–17% | 33% (2/6) |
| Latency, typical | ~16 s | **~49 s** (max 80 s) |

**Per question:**
- **U1 biryani** and **U3 weight loss:** refused at the guardrail (score 40) in 2–5 s, instead of a ~16 s made-up answer.
- **U2 haze:** passed the guardrail (60), retrieved twice, then "not found". Correct, but 52 s.
- **U4 "transform data":** passed the guardrail (60), the grader passed it, and it was **answered** (uncited), 74 s.

**My prediction vs actual:**
- Unanswerable refused by the guardrail: predicted 2/4, **actual 2/4** (but U2, not U4, was caught later by max attempts).
- False refusals: predicted 4/6, **actual 0/6**.
- Latency: predicted ~75 s, actual p50 49 s.

---

## Why it still fails: three root causes

### 1. The guardrail can't separate borderline questions
The 1B model only uses a few score buckets (40, 60, 75, 85). **Score 60 contains both kinds:** answerable A4 and A6, and unanswerable U2 and U4. No threshold works: 61 refuses good questions, and 60 lets bad ones through. **The threshold has zero margin.** The fix is a guardrail that discriminates better: a prompt with examples, a bigger model, or a similarity check against the corpus.

### 2. Search depends on wording (the paraphrase and acronym problem)
- With the golden A1 wording, search found ADAPT (`2611.16114`). With "What is ADAPT and how does it improve agent planning?", it **didn't**: it found *Self-Improve* (×2) and *Self-Adaptation*. The grader passed them and the answer described the wrong paper, with a valid citation.
- Likely cause: the analyzer stems "ADAPT" to `adapt`, the same as "adaptation", so the paper's **name** is lost among papers about adapting.
- All 3 retrieved chunks are usually from **one paper**, so the model sees only one source.
- The fix belongs in search: boost exact title matches, add a reranker, keep one chunk per paper.

### 3. The model invents citations
- A2, A3 and A6 cited arXiv IDs that were **never retrieved**. A2's content correctly describes the retrieved paper, but it cites 6 made-up IDs and not the real one (`2611.25235`).
- Fingerprint: repeated endings (`2206.06441` / `1906.06441`, `1806.07741` / `2006.07741`).
- **Hypothesis "copied from reference lists" tested and rejected:** the IDs are not in the retrieved `chunk_text`.
- The sources rule kept every fake ID out of `sources`. The fix belongs in generation: list the allowed IDs in the prompt, use structured citations, or strip non-retrieved citations from the answer.
-Eval false alarm: compared citations to the first search only; the agent's rewritten searches retrieve other papers. Fixed by also accepting IDs present in sources."
---

## Summary

> The agent's guardrail eliminated hallucinated answers to clearly off-topic questions (biryani, weight loss: refused in 2–5 s instead of a 16 s made-up answer), with zero false refusals in this run. But it's about 3× slower, borderline questions still get through because the 1B guardrail's scores don't separate them, search still depends on wording, and the model still invents citations. I measured all of this with an eval that compares both systems on the same golden set.

---

## Next

- [ ] Full comparison: 3 runs each for `/ask` and `/ask-agentic` (flush Redis first)
- [ ] Guardrail: few-shot prompt, re-calibrate on the golden set (add borderline and paraphrased questions)
- [ ] Search: title boost, one chunk per paper, reranker
- [ ] Generation: allowed-ID list in the prompt; strip non-retrieved citations
- [ ] Grader: fail closed; skip the wasted final rewrite
- [ ] Honest error message when the guardrail fails ("temporarily unavailable", not "out of scope")
- [ ] Langfuse: align the SDK and server versions