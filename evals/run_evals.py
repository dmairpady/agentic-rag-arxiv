"""Black-box RAG eval: calls the running API the way a user would, checks every answer,
prints scores and hard gates, and saves every answer for human spot-checks.

    uv run python -m evals.run_rag_eval            # needs the API (localhost:8000) and Ollama running

Each question runs RUNS times, because a small LLM does not answer the same way every time.
"""
import json
import re
import time
from pathlib import Path

import httpx

API = "http://localhost:8000/api/v1"
GOLDEN = Path("evals/golden.json")
RESULTS = Path("evals/results.json")
TOP_K = 3
RUNS = 3
MODEL = "llama3.2:1b"

CITATION = re.compile(r"arXiv:\s*(\d{4}\.\d{4,5})(?:v\d+)?", re.IGNORECASE)


def base_id(arxiv_id: str) -> str:
    """'2611.16114v1' -> '2611.16114', so a citation with or without the version still matches."""
    return re.sub(r"v\d+$", "", arxiv_id)


def extract_citations(answer: str) -> list[str]:
    """All arXiv ids cited in the answer text, without version, in order, no duplicates."""
    return list(dict.fromkeys(CITATION.findall(answer)))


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
    cited_set = set(cited)
    retrieved_set = set(retrieved)
    invalid = cited_set - retrieved_set
    return list(invalid)


def unanswerable_ok(cited: list[str], sources: list[str]) -> bool:
    """Unanswerable: True only if the answer cites nothing AND the API returned no sources.

    unanswerable_ok([], [])          -> True
    unanswerable_ok([], ["...pdf"])  -> False   (today's code fails here even on a correct refusal)
    unanswerable_ok(["a"], [])       -> False   (cited a paper for a question it cannot answer)
    """
    return not cited and not sources


# ---------------------------------------------------------------------------
# Runner (no changes needed below)
# ---------------------------------------------------------------------------

def retrieve(client: httpx.Client, question: str) -> list[str]:
    """The ids the system retrieves for this question (same search /ask uses)."""
    r = client.post(f"{API}/hybrid-search/", json={"query": question, "size": TOP_K, "use_hybrid": True})
    r.raise_for_status()
    return [base_id(h["arxiv_id"]) for h in r.json()["hits"]]


def ask(client: httpx.Client, question: str) -> dict:
    r = client.post(f"{API}/ask", json={"query": question, "top_k": TOP_K, "use_hybrid": True, "model": MODEL})
    r.raise_for_status()
    return r.json()


def main() -> None:
    cases = json.loads(GOLDEN.read_text())
    ids = [c["id"] for c in cases]
    assert len(ids) == len(set(ids)), f"Duplicate case ids in {GOLDEN}: fix them first"

    rows = []
    with httpx.Client(timeout=300) as client:
        for case in cases:
            for run in range(1, RUNS + 1):
                t0 = time.perf_counter()
                retrieved = retrieve(client, case["question"])
                resp = ask(client, case["question"])
                cited = extract_citations(resp["answer"])
                row = {"id": case["id"], "type": case["type"], "run": run, "question": case["question"],
                       "retrieved": retrieved, "cited": cited, "sources": resp["sources"],
                       "answer": resp["answer"], "seconds": round(time.perf_counter() - t0, 1)}
                row["invalid_citations"] = invalid_citations(cited, retrieved)
                if case["type"] == "answerable":
                    expected = [base_id(e) for e in case["expected_papers"]]
                    row["hit_at_k"] = hit_at_k(retrieved, expected)
                    row["cites_expected"] = any(c in expected for c in cited)
                else:
                    row["unanswerable_ok"] = unanswerable_ok(cited, resp["sources"])
                    row["invented_answer"] = bool(cited)      # cited papers for an unanswerable question
                rows.append(row)
                print(f"{case['id']} run {run}: cited={cited} retrieved={retrieved} ({row['seconds']}s)")

    RESULTS.write_text(json.dumps(rows, indent=1))
    ans = [r for r in rows if r["type"] == "answerable"]
    una = [r for r in rows if r["type"] == "unanswerable"]
    pct = lambda xs: f"{100 * sum(xs) / len(xs):.0f}%" if xs else "n/a"

    print("\n=== RESULTS ===")
    print(f"answerable   hit@{TOP_K}: {pct([r['hit_at_k'] for r in ans])}   "
          f"cites expected paper: {pct([r['cites_expected'] for r in ans])}")
    print(f"unanswerable fully OK (no citations AND no sources): {pct([r['unanswerable_ok'] for r in una])}")

    invented = [f"{r['id']}#{r['run']}" for r in una if r["invented_answer"]]
    bad_cites = [f"{r['id']}#{r['run']}:{r['invalid_citations']}" for r in rows if r["invalid_citations"]]
    print(f"\nHARD GATE invented answers to unanswerable questions: {invented or 'none'}")
    print(f"HARD GATE citations of papers that were not retrieved: {bad_cites or 'none'}")
    print(f"\nEvery answer saved to {RESULTS}: spot-check a few by hand.")


if __name__ == "__main__":
    main()
