# Agentic RAG over arXiv: tested and hardened
Built on the [jamwithai production-agentic-rag-course](https://github.com/jamwithai/production-agentic-rag-course) (Weeks 1–5).
My additions: eval harness, PDF truncation fix, rate-limit backoff, citation-based sources.

## Engineering notes
Week-by-week notes: predictions, measurements, bugs found and fixes.
- [Week 2: ingestion pipeline](docs/notes/week2.md)
- [Week 3: OpenSearch & BM25](docs/notes/week3.md)
- [Week 4: chunking & hybrid search (33% of papers were silently unsearchable)](docs/notes/week4.md)
- [Week 5: RAG + eval harness](docs/notes/week5.md)
- [Week 6: Langfuse tracing & Redis cache (generation = 95% of latency)](docs/notes/week6.md)
## What I found and fixed

| Problem | Before | After |
|---|---|---|
| Long PDFs rejected by Docling (page limit) | 67% papers searchable | 98% (parse first 30 pages, flag truncated) |
| Jina 429 rate limits left papers unindexed (no retry) | 37 papers failed | 0 (pacing + exponential backoff) |
| /ask listed all retrieved papers as sources, cited or not | unanswerable OK: 0% | 83% (sources = retrieved ∩ cited) |

## Eval harness (black-box, 10 golden questions × 3 runs, llama3.2:1b)
- Retrieval hit@3: **100%**
- Unanswerable handled correctly: **83%**
- Hard gates: invented citations to non-retrieved papers → **caught** (U2#2 invented 2301.03677)
- **Known gap:** 1B model still answers ~2/12 off-topic questions using keyword homonyms
  ("weight loss" → *Weight Space Programming*). Next fix: relevance gate on raw BM25/cosine
  scores before calling the LLM (not on RRF, because RRF scores are rank-based).
- Known limitation: /ask-stream sends sources before the answer, so it can't filter by citation.
- Answer cites the expected paper: **11–17%** (answers are mostly grounded but uncited;
  the 1B model ignores the citation instruction, so the next step is a prompt or model upgrade)

  ## Run the eval
```bash
docker compose up --build -d      # API, OpenSearch, Ollama must be running
uv run python -m evals.run_evals  # writes evals/results.json
```
Golden set: `evals/golden.json` (6 answerable, 4 unanswerable questions)# The Mother of AI Project


## v2: Agentic RAG (LangGraph): guardrail → retrieve → grade → rewrite → answer

| 3 runs each, same 10-question golden set | Pipeline `/ask` (Week 5 run) | Agent `/ask-agentic` |
|---|---|---|
| Retrieval hit@3 | 100% | 100% |
| Unanswerable questions answered anyway | 100% (no refusal path) | **25%** |
| Answerable questions wrongly refused | n/a | **0%** |
| Answer cites the expected paper | 11% | 22% |
| Runs with invented citation IDs | 1 | 7 |
| Latency p50 / max (CPU, llama3.2:1b) | 14 s / 45 s | 48 s / 166 s |

**Course bugs I found and fixed:** a missing `get_langchain_model` (every agent LLM step was silently
falling back: spotted from a score of exactly 50 and a 3 ms response), a factory that rejected `model`,
and agent `sources` that were always empty (now retrieved ∩ cited).

**Known gaps:**
- The 1B guardrail scores borderline questions in the same bucket (60) as valid ones, so no threshold separates them.
- Retrieval depends on wording: stemming turns "ADAPT" into "adapt".
- The model invents citation IDs.

Next (v2.1): label each chunk with its arXiv ID in the prompt and re-measure.
Notes: [docs/notes/week7.md](docs/notes/week7.md)


## 📄 License

MIT License - see [LICENSE](LICENSE) file for details.
