"""Re-parse papers that were stored without text (pdf_processed = false), using the fixed
parser that truncates long PDFs to PDF_PARSER__MAX_PAGES instead of skipping them.

PDFs missing from the cache (it lives inside the container and is wiped when the container
is recreated) are downloaded again, with a pause between downloads to respect arXiv.

Run INSIDE the Airflow container (the PDFs and Docling live there):
    docker exec -w /opt/airflow rag-airflow python -m src.scripts.reparse_skipped

Safe to re-run: only papers still without text are selected, so a second run has nothing to do.
"""
import asyncio
from collections import Counter
from datetime import datetime

from src.db.factory import make_database
from src.repositories.paper import PaperRepository
from src.schemas.arxiv.paper import ArxivPaper
from src.services.arxiv.factory import make_arxiv_client
from src.services.pdf_parser.factory import make_pdf_parser_service

DOWNLOAD_PAUSE_SECONDS = 3   # arXiv asks for at most ~1 request every 3 seconds


async def main() -> None:
    database = make_database()
    arxiv_client = make_arxiv_client()
    parser = make_pdf_parser_service()
    outcome = Counter()

    with database.get_session() as session:
        repo = PaperRepository(session)

        # Collect the IDs FIRST. Each successful update removes a paper from the
        # "unprocessed" set, so paging through that set with an offset would skip papers.
        ids = [p.arxiv_id for p in repo.get_unprocessed_papers(limit=10_000)]
        print(f"{len(ids)} papers without text\n")

        for arxiv_id in ids:
            paper = repo.get_by_arxiv_id(arxiv_id)
            pdf_path = arxiv_client._get_pdf_path(arxiv_id)

            try:
                if not pdf_path.exists():
                    # Rebuild the arXiv-format record from the database row, then download again
                    arxiv_paper = ArxivPaper(
                        arxiv_id=paper.arxiv_id,
                        title=paper.title,
                        authors=list(paper.authors or []),
                        abstract=paper.abstract,
                        categories=list(paper.categories or []),
                        published_date=paper.published_date.isoformat(),
                        pdf_url=paper.pdf_url,
                    )
                    downloaded = await arxiv_client.download_pdf(arxiv_paper)
                    await asyncio.sleep(DOWNLOAD_PAUSE_SECONDS)
                    if downloaded is None:
                        print(f"{arxiv_id}: download failed")
                        outcome["download_failed"] += 1
                        continue
                    pdf_path = downloaded
                    outcome["downloaded_again"] += 1

                content = await parser.parse_pdf(pdf_path)
                if content is None:
                    print(f"{arxiv_id}: parser returned nothing (e.g. file over the size limit)")
                    outcome["parser_returned_nothing"] += 1
                    continue

                # Same fields the ingestion pipeline saves (metadata_fetcher._serialize_parsed_content)
                paper.raw_text = content.raw_text
                paper.sections = [{"title": s.title, "content": s.content} for s in content.sections]
                paper.references = list(content.references)
                paper.parser_used = content.parser_used.value if content.parser_used else None
                paper.parser_metadata = content.metadata or {}   # includes pages_parsed / total_pages / truncated
                paper.pdf_processed = True
                paper.pdf_processing_date = datetime.now()
                repo.update(paper)                                # commits THIS paper only; updated_at is set automatically

                meta = paper.parser_metadata
                note = " (truncated)" if meta.get("truncated") else ""
                print(f"{arxiv_id}: parsed {meta.get('pages_parsed')}/{meta.get('total_pages')} pages{note}")
                outcome["parsed"] += 1

            except Exception as e:
                session.rollback()   # after a failed commit the session is unusable until rolled back
                print(f"{arxiv_id}: failed: {e}")
                outcome["failed"] += 1

    print(f"\nSummary: {dict(outcome)}")


if __name__ == "__main__":
    asyncio.run(main())