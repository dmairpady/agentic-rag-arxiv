## Week 3 – BM25 search with OpenSearch

**What:**  Each paper we have arxiv_id, title, abstract, authors, categories, published_date and the full raw_text. NBuilt keyword (BM25) search over the papers: an OpenSearch index with a strict mapping, an Airflow step that copies papers from PostgreSQL into it, and a /api/v1/search endpoint

**Design choices**
- Mapping :arxiv_id,categories and pdf_url are mapped as keywords , the title and author are mapped as both text and keyword . The tile is mapped . text for searching words in it .keyword for exact matching and sorting by title.For author . text finds “Garfield” inside “Andrew Garfield”; .keyword filters or counts one exact author. published_date is mapped as date it is neither text or keyword , date type allows daterange and sorting by newest.
- Stemming(reducing the word transforming,transformer,transformation into 'transform') will have cost of its own because of this , When we do text_analyzer with title like' "Training Transformers for Data Transformation" ' here the transformers(A.I) and data transformation will stem to 'transform' so a search for ‘transformers’ also returns papers about data transformation: more results, less precise.

**What I found **
For the old week paper which was already stored in postgresql , whil e indexing function was not taking it. because during the operation the select date is set as current.Also when we parse the paper again or update using upsert operation the opensearch is derived copy of postgresql so it doesnt refresh on itself.
-PostgreSQL is the source of truth; OpenSearch keeps its own copy of the text for BM25 search. If a paper is updated in PostgreSQL but not re-indexed, OpenSearch still searches the old copy, so the new content silently can’t be found.
-An alternative is an indexed_at column: index wherever indexed_at is empty or older than updated_at.Here indexing twice is harmless. It calls OpenSearch with id=arxiv_id, so indexing the same paper again replaces the existing document instead of adding a duplicate. Re-indexing is idempotent

**What I built **
- I wrote a new script 'scripts/backfill_operations.py' - it did the backfill operations, when executing , found two bugs client.index_paper() function returns bool , then according to thaat result we kept the count of indexed and failed index paper count.Another bug is health_check() returns True/False, and I compared it with ‘green’, so it always failed.This script just re-indexed already indexed paper ,It’s idempotent because id=arxiv_id makes a second write replace the first.

**Next Improvement **
-Indexing every paper with updated_at and only if it is later than the last successful indexing run. This is called a watermark. New papers and updated ones get picked up. 
