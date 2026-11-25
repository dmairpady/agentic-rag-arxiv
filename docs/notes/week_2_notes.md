## Week 2 – Ingestion pipeline

**What:** An Airflow workflow (Mon–Fri, 06:00 UTC) fetches up to 10 cs.AI papers submitted the
previous day from the arXiv API, downloads and parses each PDF with Docling, and stores them in PostgreSQL.

**How it stays reliable**
- arXiv allows ~1 request per 3 s → the client rate-limits and retries failed requests.
- Each paper is its own download→parse pipeline; semaphores cap concurrent downloads and parses
  (polite to arXiv, bounded memory).
- `asyncio.gather(..., return_exceptions=True)` turns a crash into a per-paper result, so one bad
  PDF never stops the batch.
- A paper whose PDF fails is still stored with metadata only → still searchable by title and abstract.

**Trade-offs I'd change**
- One commit for the whole batch = all-or-nothing: a single bad row rolls back every paper.
  Fix: a savepoint per paper (one bad paper costs one paper). Upserts make re-runs safe.
- PDFs over 20 pages are skipped entirely → only the abstract is searchable.
  Fix: parse the first 20 pages and store `parsed_pages/total_pages`, so answers can say what was read.