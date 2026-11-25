# Week 5: The RAG Pipeline (`/ask`) and My Eval Harness

## What Week 5 adds

The system now **answers questions**, not just finds papers:

```
question → Jina embeds it → OpenSearch hybrid search (BM25 + k-NN, fused with RRF) → top-k chunks
        → prompt (rag_system.txt + chunks + question) → Ollama (llama3.2:1b) → answer with [arXiv:id] citations
```

| Piece | Where | Notes |
|---|---|---|
| `/api/v1/ask` | `src/routers/ask.py` | Returns `answer`, `sources`, `chunks_used`, `search_mode` |
| `/api/v1/stream` | same file | Streams tokens; sends `sources` **before** the answer |
| Prompt | `src/services/ollama/prompts/rag_system.txt` | Asks for answers only from the context, with `[arXiv:id]` citations |
| LLM | Ollama, `llama3.2:1b` | Local, CPU on my Mac |
| Request fields | `AskRequest` | `query`, `top_k`, `use_hybrid`, `model`, `categories` |

`search_mode` reports `hybrid`, or `bm25` when the query embedding fails (fallback).

---

## Setup issues

- **`/ask` returned 500 Internal Server Error.** Ollama wasn't running or ready yet (the model hadn't been pulled or loaded). Fixed by starting Ollama and making sure the model was available before calling `/ask`.
- **The API image copies `src/` at build time** (`COPY src /app/src`, no live volume). Code changes do **nothing** until `docker compose up --build -d api`.

---

## What I found

### 1. `sources` listed every retrieved paper, cited or not
For **"how do I cook biryani?"** the model answered off-topic, and `sources` still listed 3 AI papers, because sources were built from **all retrieved hits** rather than from what the answer cited. To the user this looks like the papers **support** the answer.

### 2. The model hallucinates on off-topic questions (homonyms)
- Biryani → an invented "Fikiria recipe".
- "Weight loss" → cited *Weight Space Programming*: a **valid, retrieved** paper on an unrelated topic. Same word, different meaning.
- No citation check can catch this second kind: the citation is real, the answer is still wrong.

### 3. The prompt contradicts itself
`rag_system.txt` asks for a maximum of 300 words in one place and 200 in another. Small models get confused by conflicting instructions.

---

## My eval harness (`evals/`)

**Design:** black-box. It calls the running API the way a user would.
- Retrieved IDs come from `POST /api/v1/hybrid-search/` (`size=3`).
- The answer comes from `POST /api/v1/ask`.
- **Each question is run 3 times**, because the LLM isn't deterministic and one run can hide a failure.
- Citations are extracted with the regex `arXiv:\s*(\d{4}\.\d{4,5})(?:v\d+)?`, with the version suffix stripped.
- Results are saved to `evals/results.json` for spot-checking by hand.
- Run with `uv run python -m evals.run_evals`.

**Golden set** (`evals/golden.json`): 10 questions.

| ID | Type | Expected paper |
|---|---|---|
| A1 | ADAPT | 2611.16114v1 |
| A2 | long-horizon parametric memory | 2611.25235v1 |
| A3 | Ambient SFT | 2611.23229v1 |
| A4 | cost-effective self-evolving agent | 2611.23588v1 |
| A5 | KV-LTM | 2611.21998v1 |
| A6 | federated learning | 2611.16065v1 |
| U1 | biryani | none (unanswerable) |
| U2 | Indonesia weather / haze | none |
| U3 | weight loss | none |
| U4 | "transform data from one format to another" | none (I checked the corpus has nothing on it) |

**Metrics:**
- **hit@3:** the expected paper is in the top 3 retrieved.
- **Cites expected:** the answer cites the expected paper.
- **Unanswerable fully OK:** no citations **and** no sources.

**Hard gates** (any failure fails the run):
- An invented answer to an unanswerable question.
- A citation of a paper that was **not retrieved**.

My check functions:
```python
def hit_at_k(retrieved, expected):
    return any(e in retrieved for e in expected)

def invalid_citations(cited, retrieved):
    return [c for c in cited if c not in set(retrieved)]

def unanswerable_ok(cited, sources):
    return not cited and not sources
```

**Lesson:** golden IDs must be unique. I first had duplicate IDs, which made the results ambiguous.

---

## The fix: sources come only from citations

In `ask.py`, after generation:
```python
cited = set(CITATION.findall(answer))
sources = [s for s in sources if s.rsplit("/", 1)[-1].removesuffix(".pdf") in cited]
```

- **`sources` is now retrieved ∩ cited.** It filters the **retrieved** list. My first attempt rebuilt sources from the citations, which would have turned an invented ID into a fake "source". Filtering keeps sources a subset of what was actually retrieved.
- It keeps retrieval-rank order (a `set` would randomize it).
- `chunks_used` still means chunks **sent** to the model, not chunks used in the answer.

**Prediction before re-running:** unanswerable fully OK ≈ **83%** (10/12); the hard gate **still fails** (honest sources don't stop hallucination).

---

## Results

| Metric | Before fix | After fix |
|---|---|---|
| hit@3 | 100% | 100% |
| Cites expected paper | 17% (3/18) | 11% (2/18) |
| Unanswerable fully OK | **0%** | **83%** ✅ (matches the prediction) |
| Hard gate: invented answers | U1#2, U3#2 | U2#2, U3#2 |
| Hard gate: non-retrieved citations | none | **U2#2 invented `2301.03677`**, never retrieved |

**How to read this:**
- **83% matched the prediction.** When the model doesn't cite, unrelated sources no longer appear.
- **The hard gate still fails**, as predicted. The filter cleans `sources`; it doesn't change the `answer` text.
- **Which runs fail moves around** (U1 → U2) at a similar rate (2/12). That's why each question runs 3 times.
- **17% → 11% is noise, not a regression:** one run is about 5.6 points (1/18).
- **The invalid-citation gate caught a made-up arXiv ID.** I checked `results.json`: U2#2's `sources` is `[]`, so the subset filter kept the fake ID out of sources.
- **hit@3 = 100% is on easy questions.** My golden questions echo the paper titles, so paraphrased questions may score lower.

**Diagnosis:** retrieval works; generation is the problem. Answers often use the chunks but skip the `[arXiv:...]` tag (citation compliance), and on off-topic questions the 1B model bluffs instead of refusing.

---

## Filtering sources vs gating the answer

- **Filtering sources** happens **after** the LLM. It decides which retrieved papers are shown as evidence. The answer text goes out unchanged, right or wrong.
- **Gating** happens **before** the LLM. If no retrieved chunk is relevant enough, return "not found in the indexed papers" without calling the model. With nothing to bluff from, it can't bluff.
- **The gate can't use RRF scores.** RRF is rank-based, so the top hit scores about 1/(60+1) for every query, relevant or not. It needs absolute scores: raw BM25 or cosine, or better, a cross-encoder reranker, calibrated on the golden set while tracking false refusals.

---

## Known gaps (also in the README)

- [ ] Off-topic hallucination: about 2/12 unanswerable runs. Fix: relevance gate or reranker, or Week 7's guardrail and document grading.
- [ ] Citation compliance is low (11–17%). Fix: clean prompt, few-shot examples, structured JSON output, or a bigger model.
- [ ] `/stream` sends sources before the answer exists, so it can't filter them by citation.
- [ ] Prompt contradiction (300 vs 200 words).
- [ ] Golden set needs paraphrased questions and a faithfulness check (LLM-as-judge, e.g. RAGAS or DeepEval).
- [ ] Eval should also assert that every `sources` URL is in the retrieved set.

---