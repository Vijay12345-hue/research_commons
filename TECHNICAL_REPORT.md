# Technical Report: Chanakya Research Commons

**Course**: Data Mining and Warehousing (V Semester B.Tech., 2026–27)  
**Institution**: School of Engineering, Chanakya University, Bangalore  
**Platform Name**: Chanakya Research Commons  

---

## 1. Executive Summary

Academic knowledge at Chanakya University is currently fragmented across personal PDF folders, browser bookmarks, and departmental chat groups. **Chanakya Research Commons** solves this by uniting a full-stack university collaboration portal (F1–F3) with a Lakehouse data engineering pipeline (F4) and five integrated, quantitatively evaluated data mining and analytics subsystems (F5–F9):

1. **Unified 4-Panel Discovery (F5)** combining PostgreSQL full-text search, `pgvector` semantic search (`all-MiniLM-L6-v2`), MinHash+LSH near-duplicate merging, and citation-graph PageRank.
2. **Multi-Algorithm Recommendations (F6)** blending dense content embeddings, user-based collaborative filtering, FP-Growth association rules (*"Members who saved this also saved"*), Louvain community detection, and department/profile cold-start handling.
3. **Stream-Mining Trends & Anomaly Monitoring (F7)** using 14-day sliding windows, Count-Min Sketches, spam-filtered Z-score spike alerts, and Isolation Forest behavioral outlier detection.
4. **Citation-Grounded Research Assistant (F8)** using passage-level `pgvector` retrieval, auto-detected local Ollama generation, and an offline grounded extractive MMR RAG engine that displays verifiable source passages for every claim.
5. **Institutional OLAP Analytics Dashboard (F9)** backed by a columnar **Parquet Star Schema** queried directly via **DuckDB**, featuring 4-level hierarchical drill-down (University → Department → Topic → Member), cross-department collaboration matrices, and Ward hierarchical topic clustering.

Every intelligent feature runs live inside the Django web application and has been quantitatively benchmarked against baselines on real ingested scholarly data (716 open-access papers, 14,000 citation edges) and realistic 6-month university activity (68 accounts across 11 departments, 2,281 posts/comments, 14,196 activity events).

---

## 2. System Architecture & Data Layer Design

### 2.1 Three-Tier Lakehouse Architecture

We adopted a three-tier open-source Lakehouse architecture so raw external data stays immutable, transactional features stay ACID-compliant, and institutional analytics run at columnar OLAP speeds:

| Tier | Technology | Role & Design Rationale |
|---|---|---|
| **Bronze (Raw Data Lake)** | **MinIO** (S3-compatible object store) | Stores raw uploaded PDFs (`raw/<sha256>.pdf`), extracted PDF JSON (`metadata/`, `processed/`), immutable external API/RSS responses (`raw/external/openalex/`, `arxiv/`, `rss/`), and mirrored Parquet warehouse tables (`warehouse/*.parquet`). Guarantees full auditability and replay without re-hitting external APIs. |
| **Silver (Operational & Vector Store)** | **PostgreSQL 16 + `pgvector`** | Stores normalized relational models (`Profile`, `DiscussionPost`, `ResearchResource`, `SavedResearchItem`, `ExternalPaper`, `PaperCitation`, `ActivityEvent`) alongside 384-dimensional cosine-indexed embeddings (`ResearchEmbedding`, `DiscussionEmbedding`, `ProfileEmbedding`, `ExternalPaper.embedding`, `DocumentChunk.embedding`). Keeps transactional joins and vector similarity in a single ACID engine. |
| **Gold (Columnar Analytics Warehouse)** | **Apache Parquet + DuckDB** | Periodic ETL (`institutional_analytics/warehouse.py`) transforms operational records into a 7-table **Dimensional Star Schema** written to local Parquet files and synced to MinIO. **DuckDB** executes analytical SQL aggregations and multi-level drill-downs directly over Parquet with zero load into RAM-heavy BI servers. |

### 2.2 Dimensional Star Schema (F9 Warehouse)

```text
                       +-------------------+
                       |     dim_date      |
                       | date_key (PK)     |
                       | full_date, month  |
                       | quarter, week     |
                       +---------+---------+
                                 |
+-------------------+  +---------v---------+  +-------------------+
|  dim_department   |  |   fact_activity   |  |     dim_topic     |
| department_id (PK)|<-| event_id (PK)     |->| topic_id (PK)     |
| dept_name, code   |  | date_key (FK)     |  | topic_name        |
| school_name       |  | user_id (FK)      |  | cluster_id (Ward) |
+-------------------+  | department_id (FK)|  | cluster_label     |
                       | topic_id (FK)     |  +-------------------+
+-------------------+  | resource_id (FK)  |
|    dim_member     |<-| event_type        |  +-------------------+
| user_id (PK)      |  | weight            |->|   dim_resource    |
| username, role    |  +-------------------+  | resource_id (PK)  |
| department_id     |                         | title, pagerank   |
| school_name       |  +-------------------+  | save_count        |
+-------------------+  |fact_collaboration |  | discussion_count  |
                       | source_user_id    |  +-------------------+
                       | target_user_id    |
                       | source_dept_id    |
                       | target_dept_id    |
                       | interaction_type  |
                       | date_key, weight  |
                       +-------------------+
```

### 2.3 Corpus & Synthetic University Data Summary

| Dataset Metric | Problem Statement Target | Achieved Value |
|---|---|---|
| External paper records with abstracts | ≥ 500 | **716 canonical papers** (OpenAlex + arXiv + RSS) |
| Citation links ingested | Where available (OpenAlex) | **14,000 directed edges** across 12,416 nodes (148 internal corpus links) |
| Members & departments | ≥ 50 members across ≥ 6 depts | **68 users across 11 departments** (all 6 Chanakya Schools) |
| Posts & comments | ≥ 2,000 | **2,281** (551 posts + 1,730 comments) + 1,990 upvotes |
| Save, view & search events | ≥ 10,000 over ≥ 6 months | **14,196 events across 187 days (> 6 months)** |
| Follow links | Realistic social graph | **357 member follows** + topic follows |
| RAG indexed passages | Stored library & papers | **1,978 vector-indexed `DocumentChunk` passages** |

**Zero-Schema-Change Deployment Readiness**: All synthetic members use the `@synth.chanakya.edu.in` domain and populate standard operational tables (`auth_user`, `accounts_profile`, `discussions_discussionpost`, `research_library_savedresearchitem`, `trends_activityevent`). At production launch, synthetic records can be purged with `--reset` and replaced by real university accounts without modifying a single database table or migration.

---

## 3. Intelligent Features: Algorithms Chosen & Design Rationale

### 3.1 F4: Incremental External Content Ingestion
- **Sources**: OpenAlex REST API (reconstructing abstracts from `abstract_inverted_index` and harvesting `referenced_works`), arXiv Atom API, and curated open RSS feeds (`feedparser`).
- **Incremental Refresh**: Each batch logs a `RawIngestionBatch` with a `watermark_date` (`from_publication_date`), allowing `run_scheduled_ingestion` (Python scheduler or cron/Task Scheduler) to pull only new records without reprocessing previously ingested batches.

### 3.2 F5: Unified Search, Entity Resolution & Citation PageRank
- **Embedding Model (`sentence-transformers/all-MiniLM-L6-v2`)**: Chosen because it produces compact 384-dimensional unit-normalized embeddings, runs fast on standard laptop CPUs (~700 papers embedded in seconds), and captures semantic paraphrasing missed by exact keywords.
- **OR-Tokenized PostgreSQL FTS + `pgvector` Hybrid Ranking**: Multi-word scholarly queries are tokenized into OR-combined `SearchQuery` terms ranked via `ts_rank` (avoiding brittle AND-conjunction zero-result failures), normalized to `[0, 1]`, and blended with cosine similarity (`1 - CosineDistance / 2`) and citation-graph PageRank:
  $$\text{Score}(q, d) = 0.35 \cdot \text{Lexical}(q, d) + 0.50 \cdot \text{Semantic}(q, d) + 0.15 \cdot \text{PageRank}(d)$$
- **Near-Duplicate Detection & Entity Resolution (`datasketch`)**: Exact DOI/arXiv matching fails when preprints lack DOIs or carry punctuation/subtitle edits. We combine exact normalized DOI/arXiv lookup with a **128-permutation MinHash + LSH index** (`threshold=0.55`) over word unigrams, bigrams, and character 3-grams, paired with **author entity resolution** mapping `"Ashish Vaswani"`, `"A. Vaswani"`, and `"Vaswani, A."` to canonical `(surname, first_initial)` keys. Merged records appear once with all sources listed (e.g., `["OpenAlex", "arXiv"]`) and an audit trail in `DuplicateCandidateLink`.
- **Citation Graph PageRank (`NetworkX`)**: Directed edges (`citing_paper -> cited_paper`) form a 12,416-node `nx.DiGraph`. Running `nx.pagerank(G, alpha=0.85)` blended with log-normalized global citation counts promotes authoritative foundational papers within each topic.

### 3.3 F6: Hybrid Recommendations, FP-Growth & Community Detection
- **Hybrid Paper Recommender**: Combines (a) **Content-Based** cosine similarity between the user's preference vector (mean embedding of saved papers + profile interest embedding) and candidate library resources, (b) **User-Based Collaborative Filtering** (cosine similarity over user save baskets), (c) **FP-Growth Association Rule Boost**, and (d) log-popularity.
- **Cold-Start Handling**: New users with zero saved papers receive a weighted blend of their semantic profile/topic vector (`0.70`) and department/university popularity (`0.30`), falling back to department-popular papers if their profile is blank.
- **FP-Growth Association Rules (`mlxtend`)**: Chosen over Apriori because FP-Growth builds a compact FP-tree without generating exponential candidate itemsets. Mines pairwise rules (`support`, `confidence`, `lift`) powering **"Members who saved this also saved"** on every library item detail page.
- **Louvain Community Detection (`NetworkX`)**: Builds a weighted researcher graph from follows (`w=2.0`), co-saved papers (`w=1.0`), shared topics (`w=0.8`), and discussion comments (`w=1.5`), then runs `nx.community.louvain_communities`. Recommending researchers inside the same research community but different departments surfaces high-value cross-disciplinary collaborators.

### 3.4 F7: Stream Mining Trends, Spike Alerts & Anomaly Monitoring
- **Sliding Window + Count-Min Sketch**: Aggregates topic events in a recent 14-day sliding window against 10 historical 14-day baseline windows, simultaneously maintaining a **Count-Min Sketch** (`width=256, depth=4`, Blake2b hashes) to demonstrate sub-linear heavy-hitter frequency estimation.
- **Spam-Filtered Spike Detection**: During initial evaluation, automated burst traffic from planted spam accounts polluted raw topic counts and caused 2 false spike alerts. By running anomaly detection first and filtering high-severity flagged spam accounts from the trend stream before computing Z-scores ($z = (\text{cur} - \mu) / \sigma_{\text{eff}} \ge 3.0$, growth $\ge 100\%$), organic topic spikes are isolated cleanly.
- **Spam & Abnormal Activity Detection (`scikit-learn`)**: Extracts an 8-dimensional behavioral feature vector per member (total posts, max posts/24h, max posts/1h, pairwise Jaccard duplicate-post ratio, comment volume & 24h flood rate, event volume & 24h velocity), standardizes with `StandardScaler`, and runs **Isolation Forest** (`n_estimators=150`) combined with explainable behavioral rules so admins receive transparent evidence for every flag.

### 3.5 F8: Retrieval-Augmented Research Assistant (RAG)
- **Passage Indexing**: Splits Chanakya Library descriptions, extracted MinIO PDF text (`pypdf`), and `ExternalPaper` abstracts into overlapping ~900-character `DocumentChunk` passages embedded with `all-MiniLM-L6-v2`.
- **Hybrid Retrieval & Diversity**: Retrieves top-24 chunks via `pgvector` CosineDistance, reranks using `0.75 * semantic + 0.25 * lexical_overlap` (+0.03 library preference), and deduplicates by paper title so the top-6 passages represent 6 distinct sources.
- **Grounded Generation**: Auto-detects a local **Ollama** instance (`OLLAMA_URL`) if running; otherwise executes a deterministic **Grounded Extractive MMR (Maximal Marginal Relevance) Synthesizer** that selects top diverse, question-aligned sentences from the retrieved passages and attaches explicit `[1]..[6]` inline citations. Every retrieved passage is displayed side-by-side so researchers can verify every claim.

### 3.6 F9: Institutional Analytics & Hierarchical Topic Clustering
- **Columnar OLAP (`DuckDB` over Parquet)**: Runs SQL views directly on `warehouse/*.parquet` for monthly engagement stacks, department-over-time activity, cross-department collaboration matrices, top saved/discussed papers, and interactive 4-level drill-down (University → Department → Topic → Member).
- **Hierarchical Topic Clustering (`scipy.cluster.hierarchy`)**: Applies Ward agglomerative clustering over topic embeddings to organize Chanakya's 13 research topics into coherent interdisciplinary macro-clusters.

---

## 4. Quantitative Evaluation & Baseline Comparisons

All results below are reproducible via `python manage.py run_evaluations` against `evaluation/ground_truth.json` and stored in `evaluation/results.json`.

### 4.1 F5 Unified Search Quality (24 Queries: 12 Domain + 12 Natural-Language Paraphrases)

| Search Method | P@5 | P@10 | Recall@10 | MRR | NDCG@10 |
|---|---:|---:|---:|---:|---:|
| Keyword FTS (Baseline) | 0.2417 | 0.2292 | 0.0917 | 0.3650 | 0.2246 |
| Semantic Only (`pgvector`) | 0.3417 | 0.2917 | 0.1167 | 0.5904 | 0.3251 |
| Hybrid (Lexical + Semantic, no PageRank) | 0.3333 | 0.2750 | 0.1100 | 0.5316 | 0.3020 |
| **Hybrid + Citation PageRank (Ours)** | **0.4417** | **0.3792** | **0.1517** | **0.7122** | **0.4168** |

**Analysis**: Semantic retrieval outperforms Keyword FTS by **+44.7% NDCG@10** because paraphrase queries (e.g., *"clean solar power generation"* vs. *"photovoltaic"*) lack exact token overlap. Adding **Citation Graph PageRank** delivers the largest jump overall (**+85.6% NDCG@10** and **+95.1% MRR** over Keyword FTS) by elevating central, highly cited topic papers into the top 5 ranks.

### 4.2 F5 Near-Duplicate Detection & Entity Resolution (80 Planted Pairs: 40 Positive, 40 Negative)

| Deduplication Method | TP | FP | FN | Precision | Recall | F1 |
|---|---:|---:|---:|---:|---:|---:|
| Exact DOI / arXiv ID (Baseline) | 10 | 0 | 30 | 1.0000 | 0.2500 | 0.4000 |
| **MinHash + LSH + Author ER (Ours)** | **39** | **0** | **1** | **1.0000** | **0.9750** | **0.9873** |

**Analysis**: Exact identifier matching misses 75% of cross-source duplicates when DOIs are missing or titles/author strings vary (`"J. Smith"` vs. `"Smith, J."`). MinHash + LSH + Author Entity Resolution recovers **39/40 planted duplicates** with **zero false positives** (97.5% exact canonical paper linkage).

### 4.3 F6 Paper Recommendations (54 Active Members, Chronological 80/20 Holdout Split)

| Recommendation Method | P@5 | Recall@10 | HitRate@10 | NDCG@10 |
|---|---:|---:|---:|---:|
| Popularity (Baseline) | 0.1037 | 0.2077 | 0.6667 | 0.1763 |
| Content-Based Only (Embeddings) | 0.0407 | 0.0883 | 0.3704 | 0.0616 |
| Collaborative Filtering (User-Item Cosine) | 0.2333 | 0.3698 | 0.9259 | 0.3236 |
| **Hybrid Content + CF + FP-Growth (Ours)** | **0.2667** | **0.4244** | **0.9815** | **0.3611** |

- **Cold-Start Evaluation (5 zero-history users)**: Profile-aware hybrid recommendations raise Top-5 Topic Match from **0.6400** (Popularity baseline) to **0.7200**.
- **FP-Growth Association Rules**: **3,761 pairwise rules** mined across 55 user baskets with an average lift of **3.801x** and average confidence of **0.558**.

**Analysis**: Pure content similarity struggles when many candidate papers share broad academic phrasing, whereas Collaborative Filtering captures departmental reading communities. Blending Content + CF + FP-Growth outperforms every single-signal method (**+104.8% NDCG@10** over Popularity, **98.15% HitRate@10**).

### 4.4 F7 Trends, Spike Alerts & Spam/Anomaly Detection

| Detector | TP | FP | FN | Precision | Recall | F1 |
|---|---:|---:|---:|---:|---:|---:|
| Spike Detector: Raw Unfiltered Stream (Baseline) | 3 | 2 | 0 | 0.6000 | 1.0000 | 0.7500 |
| **Spike Detector: Spam-Filtered Sliding Window (Ours)** | **3** | **0** | **0** | **1.0000** | **1.0000** | **1.0000** |
| Spam Detector: Rule Baseline | 5 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 |
| **Spam Detector: Isolation Forest + Behavioral (Ours)** | **5** | **0** | **0** | **1.0000** | **1.0000** | **1.0000** |

- **Count-Min Sketch (`w=256, d=4`) Mean Relative Error**: **0.0000** across all 13 topics (exact accuracy in sub-linear space because $w = 256 \gg 13$ distinct topics; sketch advantage scales dramatically as user-generated tags grow to thousands).

**Analysis**: Filtering high-severity Isolation Forest spam accounts before sliding-window Z-score spike detection eliminated both spam-induced false spike alerts, raising Spike F1 from **0.75** to **1.00**.

### 4.5 F8 Research Assistant (RAG) Evaluation (12 Domain Research Questions)

| Metric | Measured Value |
|---|---|
| Backend Evaluated | `extractive_mmr_rag` (offline CPU) |
| Retrieval Hit@5 (Recall@5) | **0.8333** (10/12 questions hit gold topic papers in Top-5) |
| Retrieval MRR | **0.4222** |
| Citation Grounding Rate | **1.0000** (100% of answer claims carry verifiable `[k]` citations) |
| Average End-to-End Latency | **1,638 ms** on CPU |

---

## 5. Limitations & Honest Engineering Trade-offs

1. **Synthetic University Activity**: While external papers (716 records, 14,000 citation edges) are real OpenAlex/arXiv/RSS data, member activity is synthetically generated. Real campus behavior may exhibit noisier, stealthier spam patterns (e.g., slow-drip promotional accounts) that will require tuning `IsolationForest` contamination rates over time.
2. **Extractive vs. Generative RAG Synthesis**: Without a local GPU/Ollama model running, the built-in extractive MMR RAG fallback guarantees 100% citation faithfulness and zero hallucination, at the cost of slightly less fluid prose compared to a generative LLM. Enabling Ollama (`ollama pull llama3.2:3b`) seamlessly activates generative synthesis without code changes.
3. **Citation Graph Boundary Effect**: External papers cite thousands of works outside the 716-paper local corpus (148 internal edges out of 14,000 total edges). Blending subgraph PageRank (60%) with log-normalized global citation counts (40%) mitigates boundary bias but does not replace a full-OpenAlex PageRank computation.
4. **In-Memory MinHash Index**: `PaperDeduplicator` builds its LSH index from PostgreSQL at batch ingestion time. Beyond ~100,000 papers, MinHash signatures should be persisted in Redis (`datasketch.MinHashLSH` Redis storage backend) or PostgreSQL.

---

## 6. Deployment Plan for Chanakya University

1. **Authentication & Identity Integration**: Connect Django authentication (`django-allauth` / `mozilla-django-oidc`) to Chanakya University's Microsoft Entra ID / Google Workspace SSO so students and faculty log in automatically with `@chanakyauniversity.edu.in` credentials and synced department roles.
2. **Synthetic Data Cutover**: Run `python manage.py seed_synthetic_data --reset` (or delete `@synth.chanakya.edu.in` users), keeping the 716+ real ingested external papers intact. Zero database migrations are needed.
3. **Containerized Production Stack**: Deploy Django behind Gunicorn + Nginx (HTTPS/TLS) alongside managed PostgreSQL (`pgvector` with HNSW indexes), MinIO with bucket versioning/backups, and an optional university GPU server hosting Ollama (`llama3.2:8b` or `qwen2.5:7b`) for F8.
4. **Automated Scheduling & Monitoring**: Schedule `python manage.py run_scheduled_ingestion --once` nightly via Linux `cron` or Celery Beat to refresh external papers incrementally, recompute FP-Growth rules, Louvain communities, trend spikes, spam flags, and rebuild the Parquet Star Schema for admin analytics.
5. **Privacy & Governance**: Enforce strict visibility separation so private library notes remain visible only to their owner, while institutional analytics aggregate at department/topic/member-activity levels accessible strictly to authorized university administrators.
