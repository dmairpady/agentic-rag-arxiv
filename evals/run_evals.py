"""Black-box RAG eval: calls the running API the way a user would, checks every answer,
prints scores and hard gates, and saves every answer for human spot-checks.

    uv run python -m evals.run_evals                          # Week 6 pipeline (/ask)
    uv run python -m evals.run_evals --endpoint agentic       # Week 7 agent (/ask-agentic)
    uv run python -m evals.run_evals --endpoint agentic --runs 1   # quick smoke run first

Each question runs RUNS times, because a small LLM does not answer the same way every time.
Results go to evals/results_<endpoint>.json so the two systems can be compared side by side.
Clear the Redis cache before evaluating /ask (it would make runs 2 and 3 identical).
"""
import argparse
import json
import re
import time
from pathlib import Path

import httpx

API = "http://localhost:8000/api/v1"
GOLDEN = Path("evals/golden.json")
TOP_K = 3
MODEL = "llama3.2:1b"

CITATION = re.compile(r"arXiv:\s*(\d{4}\.\d{4,5})(?:v\d+)?", re.IGNORECASE)
GUARDRAIL_SCORE = re.compile(r"score:\s*(\d+)\s*/\s*100")
SOURCE_ID = re.compile(r"(\d{4}\.\d{4,5})(?:v\d+)?\.pdf")

# Fixed texts the agent returns when it refuses (from guardrail / out_of_scope and retrieve nodes)
GUARDRAIL_REFUSAL = "I can only help with questions about academic research papers"
MAX_ATTEMPTS_FALLBACK = "couldn't find relevant research papers after"


def base_id(arxiv_id: str) -> str:
    """'2611.16114v1' -> '2611.16114', so a citation with or without the version still matches."""
    return re.sub(r"v\d+$", "", arxiv_id)


def extract_citations(answer: str) -> list[str]:
    """All arXiv ids cited in the answer text, without version, in order, no duplicates."""
    return list(dict.fromkeys(CITATION.findall(answer)))


def source_ids(sources: list[str]) -> list[str]:
    """'https://arxiv.org/pdf/2611.16114.pdf' -> '2611.16114'."""
    return [m.group(1) for s in sources if (m := SOURCE_ID.search(s))]


def hit_at_k(retrieved: list[str], expected: list[str]) -> bool:
    """Answerable, retrieval: True if at least one expected paper is among the retrieved ids.

    hit_at_k(["a", "b", "c"], ["b"]) -> True
    hit_at_k(["a", "b", "c"], ["x"]) -> False
    """
    for ele in expected:
        if ele in retrieved:
            return True
    return False


def invalid_citations(cited: list[str], retrieved: list[str]) -> list[str]:
    """Cited ids that were NOT retrieved, i.e. citations the model invented. [] means all valid.

    invalid_citations(["a", "z"], ["a", "b", "c"]) -> ["z"]
    """
    retrieved_set = set(retrieved)
    return [c for c in cited if c not in retrieved_set]


def unanswerable_ok(cited: list[str], sources: list[str]) -> bool:
    """Unanswerable: True only if the answer cites nothing AND the API returned no sources."""
    return not cited and not sources


def uncited_sources(sources: list[str], cited: list[str]) -> list[str]:
    """Sources the answer never cited. The API rule is sources = retrieved AND cited, so [] expected."""
    cited_set = set(cited)
    return [s for s in source_ids(sources) if s not in cited_set]


def outcome(answer: str) -> str:
    """How the system handled the question: answered, or which kind of refusal."""
    if GUARDRAIL_REFUSAL in answer:
        return "guardrail_refusal"
    if MAX_ATTEMPTS_FALLBACK in answer:
        return "max_attempts_fallback"
    return "answered"


def guardrail_score(resp: dict) -> int | None:
    """The guardrail's 0-100 score, read from reasoning_steps (agent only)."""
    for step in resp.get("reasoning_steps", []):
        if m := GUARDRAIL_SCORE.search(step):
            return int(m.group(1))
    return None


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------

def retrieve(client: httpx.Client, question: str) -> list[str]:
    """The ids hybrid search retrieves for this question (the agent's FIRST retrieval uses the same search;
    after a query rewrite the agent may retrieve other papers, so treat invalid citations there with care)."""
    r = client.post(f"{API}/hybrid-search/", json={"query": question, "size": TOP_K, "use_hybrid": True})
    r.raise_for_status()
    return [base_id(h["arxiv_id"]) for h in r.json()["hits"]]


def ask(client: httpx.Client, question: str, endpoint: str) -> dict:
    if endpoint == "agentic":
        r = client.post(f"{API}/ask-agentic", json={"query": question})
    else:
        r = client.post(f"{API}/ask", json={"query": question, "top_k": TOP_K, "use_hybrid": True, "model": MODEL})
    r.raise_for_status()
    return r.json()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--endpoint", choices=["ask", "agentic"], default="ask")
    parser.add_argument("--runs", type=int, default=3)
    args = parser.parse_args()
    results_path = Path(f"evals/results_{args.endpoint}.json")

    cases = json.loads(GOLDEN.read_text())
    ids = [c["id"] for c in cases]
    assert len(ids) == len(set(ids)), f"Duplicate case ids in {GOLDEN}: fix them first"

    rows = []
    with httpx.Client(timeout=300) as client:
        for case in cases:
            for run in range(1, args.runs + 1):
                t0 = time.perf_counter()
                retrieved = retrieve(client, case["question"])
                resp = ask(client, case["question"], args.endpoint)
                cited = extract_citations(resp["answer"])
                row = {
                    "id": case["id"], "type": case["type"], "run": run, "question": case["question"],
                    "outcome": outcome(resp["answer"]), "guardrail_score": guardrail_score(resp),
                    "retrieved": retrieved, "cited": cited, "sources": resp["sources"],
                    "answer": resp["answer"], "seconds": round(time.perf_counter() - t0, 1),
                }
                # The agent may rewrite and search again; anything in sources was really retrieved by it
                row["invalid_citations"] = invalid_citations(cited, retrieved + source_ids(resp["sources"]))
                row["uncited_sources"] = uncited_sources(resp["sources"], cited)
                if case["type"] == "answerable":
                    expected = [base_id(e) for e in case["expected_papers"]]
                    row["hit_at_k"] = hit_at_k(retrieved, expected)
                    row["cites_expected"] = any(c in expected for c in cited)
                    row["refused"] = row["outcome"] != "answered"
                else:
                    row["unanswerable_ok"] = unanswerable_ok(cited, resp["sources"])
                    row["invented_answer"] = bool(cited)
                    row["answered_anyway"] = row["outcome"] == "answered"
                rows.append(row)
                print(f"{case['id']} run {run}: {row['outcome']:<22} score={row['guardrail_score']} "
                      f"cited={cited} retrieved={retrieved} ({row['seconds']}s)")

    results_path.write_text(json.dumps(rows, indent=1))
    ans = [r for r in rows if r["type"] == "answerable"]
    una = [r for r in rows if r["type"] == "unanswerable"]
    pct = lambda xs: f"{100 * sum(xs) / len(xs):.0f}%" if xs else "n/a"
    secs = sorted(r["seconds"] for r in rows)

    print(f"\n=== RESULTS ({args.endpoint}, {args.runs} run(s) per question) ===")
    print(f"answerable   hit@{TOP_K}: {pct([r['hit_at_k'] for r in ans])}   "
          f"cites expected paper: {pct([r['cites_expected'] for r in ans])}")
    print(f"answerable   REFUSED (false refusals): {pct([r['refused'] for r in ans])}   "
          f"by guardrail: {sum(r['outcome'] == 'guardrail_refusal' for r in ans)}   "
          f"by max-attempts: {sum(r['outcome'] == 'max_attempts_fallback' for r in ans)}")
    print(f"unanswerable fully OK (no citations AND no sources): {pct([r['unanswerable_ok'] for r in una])}")
    print(f"unanswerable answered anyway (no refusal, cited or not): {pct([r['answered_anyway'] for r in una])}")
    print(f"latency      p50: {secs[len(secs) // 2]}s   max: {secs[-1]}s")

    if any(r["guardrail_score"] is not None for r in rows):
        print("\nGuardrail score per question (min-max over runs; threshold 60):")
        for case in cases:
            scores = [r["guardrail_score"] for r in rows if r["id"] == case["id"] and r["guardrail_score"] is not None]
            if scores:
                print(f"  {case['id']:<4} {case['type']:<13} {min(scores)}-{max(scores)}")

    invented = [f"{r['id']}#{r['run']}" for r in una if r["invented_answer"]]
    bad_cites = [f"{r['id']}#{r['run']}:{r['invalid_citations']}" for r in rows if r["invalid_citations"]]
    bad_sources = [f"{r['id']}#{r['run']}:{r['uncited_sources']}" for r in rows if r["uncited_sources"]]
    print(f"\nHARD GATE invented answers to unanswerable questions: {invented or 'none'}")
    print(f"HARD GATE citations of papers that were not retrieved: {bad_cites or 'none'}")
    print(f"HARD GATE sources the answer never cited: {bad_sources or 'none'}")
    print(f"\nEvery answer saved to {results_path}: spot-check a few by hand.")


if __name__ == "__main__":
    main()