"""Backfill: chunk every paper in Postgresql.


Usage: uv run python -m scripts.backfill_chunks
"""
from src.db.factory import make_database
from src.repositories.paper import PaperRepository
from src.services.opensearch.factory import make_opensearch_client
from src.services.indexing.factory import make_hybrid_indexing_service
import asyncio
PAGE_SIZE = 50


def paper_to_dict(paper) -> dict:
    paper_doc = {
                "arxiv_id": paper.arxiv_id,
                "title": paper.title,
                "authors": paper.authors,
                "abstract": paper.abstract,
                "categories": paper.categories,
                "published_date": paper.published_date,
                "raw_text": paper.raw_text if hasattr(paper, "raw_text") and paper.raw_text else "",  # Include PDF content
                "id" : str(paper.id),
                "sections":paper.sections            }
    return paper_doc
    

async def index_slowly(papers_data, pause_seconds=10, retries=3):
    service = make_hybrid_indexing_service()
    failed = []
    for paper in papers_data:
        for attempt in range(retries + 1):
            stats = await service.index_papers_batch(papers=[paper], replace_existing=True)
            if not stats["total_errors"]:
                break                                   # success
            if attempt < retries:
                wait = 30 * 2 ** attempt                # 30s, 60s, 120s: exponential backoff
                print(f"{paper['arxiv_id']}: error, retrying in {wait}s")
                await asyncio.sleep(wait)
        else:
            failed.append(paper["arxiv_id"])            # still failing after all retries
        await asyncio.sleep(pause_seconds)
    return failed   



def main() -> None:
    client = make_opensearch_client()
    if not client.health_check():
        print("OpenSearch client is not healthy. Please check the OpenSearch service.")
        return
    client.setup_indices(force=False)

    database = make_database()
    total_chunks_indexed = total_errors = 0
    with database.get_session() as session:
        repo = PaperRepository(session)
        total = repo.get_count()
        papers_data = []
        for offset in range(0, total, PAGE_SIZE):
            papers_data += [paper_to_dict(p) for p in repo.get_all(limit=PAGE_SIZE, offset=offset)]
    from pathlib import Path
    only = Path("failed_ids.txt")
    if only.exists():
        wanted = set(only.read_text().split())
        papers_data = [d for d in papers_data if d["arxiv_id"] in wanted]
        print(f"Retrying only {len(papers_data)} papers from failed_ids.txt")
        failed = asyncio.run(index_slowly(papers_data))
        print(f"failed: {len(failed)} -> {failed}")


if __name__ == "__main__":
    main()