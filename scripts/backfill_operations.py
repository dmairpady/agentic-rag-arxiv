
"""Week 3 (paper-level index). Superseded by scripts/backfill_chunks.py from Week 4.
Safe to run repeatedly: documents are indexed by arxiv_id, so a re-run replaces them.
Usage: uv run python -m scripts.backfill_operations.py
"""
from src.db.factory import make_database
from src.repositories.paper import PaperRepository
from src.services.opensearch.factory import make_opensearch_client

PAGE_SIZE = 50


def paper_to_document(paper) -> dict:
    paper_doc = {
                "arxiv_id": paper.arxiv_id,
                "title": paper.title,
                            "authors": ", ".join(paper.authors) if isinstance(paper.authors, list) else str(paper.authors),
                            "abstract": paper.abstract,
                            "categories": paper.categories,
                            "pdf_url": paper.pdf_url,
                            "published_date": paper.published_date.isoformat()
                            if hasattr(paper.published_date, "isoformat")
                            else str(paper.published_date),
                            "raw_text": paper.raw_text
                            if hasattr(paper, "raw_text") and paper.raw_text
                            else "",  # Include PDF content
                            "created_at": paper.created_at.isoformat()
                            if hasattr(paper.created_at, "isoformat")
                            else str(paper.created_at),
                            "updated_at": paper.updated_at.isoformat()
                            if hasattr(paper.updated_at, "isoformat")
                            else str(paper.updated_at),
                }
    return paper_doc
    



def main() -> None:
    client = make_opensearch_client()
    if not client.health_check():
        print("OpenSearch client is not healthy. Please check the OpenSearch service.")
        return
    client.create_index(force=False)

    database = make_database()
    indexed = failed = 0
    with database.get_session() as session:
        repo = PaperRepository(session)
        total = repo.get_count()
        for offset in range(0, total, PAGE_SIZE):
            papers = repo.get_all(limit=PAGE_SIZE, offset=offset)
            for paper in papers:
                try:
                    doc = paper_to_document(paper)
                    if client.index_paper(doc):
                        indexed += 1
                    else:
                        failed += 1
                        print(f"Failed to index paper {paper.arxiv_id}")
                except Exception as e:
                    print(f"Failed to index paper {paper.arxiv_id}: {e}")
                    failed += 1

    print(f"indexed {indexed} / failed {failed} / total {total}")


if __name__ == "__main__":
    main()