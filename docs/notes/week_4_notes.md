## Week 4 – Chunking + hybrid search (BM25 + vectors, RRF)

**What was built:** (1–2 lines: section-based chunks, Jina embeddings, a new chunk index
with text + vectors, hybrid search endpoint fusing BM25 and vector results with RRF)
For the downloaded , parsed and stored papers in PostgreSQL database, we now run the chunking , so this each papaer gets chunkedand gets meaning vector which uses Jina for embedding chunk ,the each paper into section and then store it 

**Design choices**
- Entire paper getting chunked to one vectore has its own disadvantage it loses its meaning, it cecomes diluted,the size limit every embedding model will have its own sizze limit for Jina it is 8000 tokens so the rest wil be chopedoff. Even if whole paper is smehoe found, ut we need to give this whole content to LLM for answering thus taking the API token cost.
- Section-based chunking: For section size 100-800- the section becomes one chunk, if section is under 100 words it will be merged with the previous one , if it above 800  it will be split with 600 and 100 words of overlap- this overlap prevents cutting in half. For no section it will fall back to 600 word chunk. Every chunk will have its title and abstract as its header so we know from which paper it has come from. 
- Hybrid + RRF: Here we are combining hybrid search with technique 'rrf' and rank_constant , it ask the vector search for twice conntent, so this combination gives more data. 
- Fallback: If Jina embedding fails, it fall back to BM25 silently , in the response field we can know this by checking the search_mode field. (no Jina key / Jina error → BM25 only, reported in search_mode)

**What I found**
- The new index started empty → needed a full backfill (watermark can't help: new structure)
- Metadata-only papers get ZERO chunks → becasue the raw_text field is empty . For the pages more than max-page limit we had not parsed . so those content of raw_text is empty so no chunking.they vanished from search (regression vs Week 3)
- Measured: __33_ of  85 papers (__%) had no text; cause: page limit (___ log lines), 0 parser failures
- The truncation code was unreachable: _validate_pdf rejected long PDFs first, AND Docling's
  max_num_pages REJECTS long documents — page_range is what truncates (checked in Docling 2.44 source)
- Jina 429 rate limit: the client has no backoff (unlike the arXiv client), so v increased the pause between the jina api call to avoid 429 error.
-A third of the corpus was invisible to search. I found the cause (a page limit that skipped whole papers, plus a truncation setting that was never reached), fixed the parser, re-parsed and re-downloaded the skipped papers, and handled the API’s rate limiting. Searchable papers went from 67% to 98%

**What I built / fixed**
- backfill_chunks.py: (one index call for all papers, paced to stay under the rate limit, failed IDs listed)
- docling.py: truncate to the first N pages + record pages_parsed / total_pages / truncated
- reparse_skipped.py: re-parsed the skipped papers → (result line from the summary)
- Result: papers searchable via hybrid search: 8 of 100 papers searchable; 2 excluded because of empty text


**Bugs I hit (and the lesson)**
- A test on an 80-page PDF still failed after removing the page check: Docling’s max_num_pages rejects long documents. Switching to page_range=(1, N) made it parse the first N pages.”

**Next improvements**
- One chunk from title + abstract for papers without text
- Retry with exponential backoff on 429 in the Jina client
- store the pdf Cache into Docker volume so recreating the container doesnt wipe it