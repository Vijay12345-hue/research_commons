# Chanakya Research Commons — Complete Project & Viva Study Guide

**Course**: Data Mining and Warehousing (V Semester B.Tech., 2026–27)  
**Institution**: School of Engineering, Chanakya University, Bangalore  
**Purpose of this Guide**: Read this once from start to finish and you will be able to clearly explain **every layer, every feature (F1–F9), every Data Mining & Warehousing algorithm, how data flows end-to-end, and every evaluation metric** during your live demo and viva — without making mistakes.

---

## 1. The 30-Second Elevator Pitch (How to Open Your Viva)

> **"Chanakya Research Commons** is a full-stack university research discovery and collaboration platform built with **Django, PostgreSQL (`pgvector`), MinIO, Apache Parquet, and DuckDB**. Instead of research papers and ideas being scattered across personal folders and chat groups, a member can search any topic in one place and immediately get **4 views at once**: (1) deduplicated external scholarly papers, (2) papers already saved in the Chanakya Library, (3) university researchers working in that area, and (4) related campus discussions. Behind the UI, we built a **3-tier Lakehouse** and integrated real Data Mining algorithms — **MinHash+LSH deduplication, Citation PageRank, Hybrid + FP-Growth + Louvain recommendations, Sliding-Window + Count-Min Sketch + Isolation Forest trend/spam monitoring, our citation-grounded RAG assistant 'Sutra', and a DuckDB Parquet Star-Schema analytics dashboard** — and quantitatively evaluated every single one against baselines."

---

## 2. End-to-End Working of the Project (From Tip to End)

Think of the platform as a **4-stage pipeline**: **Collect → Store → Mine & Serve → Evaluate**.

```text
  EXTERNAL SCHOLARLY SOURCES                 UNIVERSITY MEMBERS (UI)
  (OpenAlex, arXiv, RSS Feeds)               (F1 Profiles, F2 Posts, F3 Library)
              |                                           |
              v                                           v
  +-----------------------+                   +-----------------------+
  | BRONZE: MinIO Lake    |  --- ELT --->     | SILVER: PostgreSQL 16 |
  | - raw/external/*.json |                   |      + pgvector       |
  | - raw/<sha256>.pdf    |                   | - Operational tables  |
  | - metadata/*.json     |                   | - 384-dim embeddings  |
  | - processed/*.json    |                   | - ActivityEvent log   |
  +-----------------------+                   +-----------+-----------+
                                                          |
                          +-------------------------------+-------------------------------+
                          |                               |                               |
                          v                               v                               v
             +------------------------+      +------------------------+      +------------------------+
             | LIVE INTELLIGENT APPS  |      |   GOLD: Parquet Star   |      |  EVALUATION BENCHMARK  |
             | - F5 Unified Search    |      |   Schema + DuckDB OLAP |      | - ground_truth.json    |
             | - F6 Recommendations   |      |   (7 Parquet tables    |      | - results.json         |
             | - F7 Trends & Spam     |      |    mirrored in MinIO)  |      | - P@K, R@K, NDCG, F1   |
             | - F8 Sutra AI (RAG)    |      | - F9 Admin Dashboard   |      |   vs. Baselines        |
             +------------------------+      +------------------------+      +------------------------+
```

### How a User Flows Through the Live App
1. **Home Page (`/`)**: Glassmorphism Chanakya campus hero with a search bar wired directly to Unified Search, clickable directory cards for every module, and the floating animated **Sutra** AI avatar in the bottom-right corner.
2. **Accounts & Profiles (`/accounts/` — F1)**: Students, faculty, researchers, and admins register, pick their **School & Department**, list **research interests & topics**, and follow other members or topics.
3. **Discussions (`/discussions/` — F2)**: Members create topic-tagged posts, attach library papers, reply in threaded comments, upvote, and browse personalized feeds (*Recommended*, *Following*, *Followed Topics*, *My Posts*).
4. **Shared Library (`/library/` — F3)**: Members upload PDFs (ingested into MinIO with SHA-256 checksums + `pypdf` text extraction) or save papers by URL, DOI (Crossref), arXiv ID, or 1-click from search. Items go into personal collections with private notes AND enter the university-wide Chanakya Library with a count of how many members saved them.
5. **External Ingestion (F4)**: Batch commands fetch real papers + citations from **OpenAlex**, **arXiv**, and **RSS feeds**, archive raw responses unchanged in MinIO, deduplicate them, embed them, and rank them with PageRank.
6. **Unified Search (`/search/` — F5)**: One query returns **4 panels** (External Papers, Chanakya Library, People, Discussions) with a toggle between `Hybrid + PageRank`, `Semantic Only`, and `Keyword Only`.
7. **Recommendations (F6)**: Personalized paper & people suggestions appear on `/accounts/dashboard/`, and **"Members Who Saved This Also Saved"** appears on every paper page (`/library/resource/<id>/`).
8. **Trends & Monitoring (`/trends/` — F7)**: Shows hot topics, active **Topic Spike Alerts**, weekly velocity charts, and (for admins) **Flagged Spam / Abnormal Accounts**.
9. **Sutra AI Research Assistant (`/assistant/` & bottom-right avatar — F8)**: Answers plain-language research questions with inline `[1], [2]` citations and displays the exact retrieved passages for verification.
10. **Institutional Analytics (`/analytics/` — F9, Admin Only)**: DuckDB SQL over Parquet Star Schema powering KPIs, engagement trends, cross-department collaboration matrix, 4-level drill-down, hierarchical topic clusters, and live evaluation tables.

---

## 3. Data Layer Explained Simply (Why We Chose This Stack)

| Layer | Tool | Plain-English Reason |
|---|---|---|
| **Object Storage (Bronze)** | **MinIO** | S3-compatible storage that keeps raw PDFs and raw OpenAlex/arXiv/RSS JSON/XML **unchanged**. If we ever change our parser, we can reprocess from MinIO without re-fetching APIs. |
| **Operational + Vector DB (Silver)** | **PostgreSQL 16 + `pgvector`** | Stores users, posts, library saves, and papers with ACID transactions, PLUS stores 384-dim semantic vectors right next to the rows so hybrid SQL + vector search runs in a single query. |
| **Analytics Warehouse (Gold)** | **Apache Parquet + DuckDB** | Relational DBs are row-oriented (great for inserts/edits, slower for big GROUP BY aggregations). Exporting a **Star Schema** to columnar **Parquet** files and querying with **DuckDB** makes OLAP analytics and drill-downs super fast with zero extra server overhead. |
| **Embeddings** | **`all-MiniLM-L6-v2`** | Free, open-source Sentence-Transformer model producing 384-dim unit vectors. Runs smoothly on a normal laptop CPU and understands meaning (e.g., *"solar power"* ≈ *"photovoltaic"*). |

### Dataset Scale in Our Running Database
- **716 canonical external papers** with abstracts (OpenAlex + arXiv + RSS) and **14,000 citation edges** across 12,416 nodes.
- **68 users across 11 Chanakya departments** (all 6 Schools).
- **199 Chanakya Library items**, **1,270 library saves**, **551 posts + 1,730 comments (= 2,281)**, **1,990 upvotes**, **357 follows**.
- **14,196 timestamped `ActivityEvent` records** spread over **187 days (> 6 months)**.
- **Zero schema changes for real deployment**: Synthetic users all use `@synth.chanakya.edu.in` and sit in the exact same tables as real users.

---

## 4. Every Data Mining & Warehousing Concept Explained Briefly

### A. F4 & F5 — ELT, Near-Duplicate Detection (MinHash + LSH), Entity Resolution & PageRank

1. **Incremental ELT Pipeline (`papers/ingestion_service.py`)**
   - **E (Extract)**: Pull JSON/XML from OpenAlex, arXiv, RSS.
   - **L (Load Raw)**: Save raw bytes untouched into MinIO (`raw/external/{source}/...`).
   - **T (Transform)**: Parse, reconstruct OpenAlex abstracts from `abstract_inverted_index`, deduplicate, embed, and store in PostgreSQL.
   - **Incremental Watermark**: Each `RawIngestionBatch` saves `watermark_date`, so scheduled refreshes only pull newer papers instead of reprocessing everything.

2. **Near-Duplicate Detection & Entity Resolution (`papers/deduplication.py`)**
   - **Problem**: The same paper can come from OpenAlex and arXiv with slightly different titles (punctuation, subtitles, typos) or author formats (`"Ashish Vaswani"` vs `"A. Vaswani"` vs `"Vaswani, A."`) and missing DOIs.
   - **How it works (4 stages)**:
     1. Exact normalized DOI match.
     2. Exact normalized arXiv ID match (stripping version suffixes like `v2`).
     3. **MinHash + LSH (`datasketch`)**: Break each title into word unigrams, bigrams, and 3-character shingles → hash into a compact **128-permutation MinHash signature** → index in **Locality-Sensitive Hashing (LSH)** so near-duplicates hash to the same buckets in sub-linear time (avoiding $O(N^2)$ pairwise comparisons!).
     4. **Author Entity Resolution**: Normalize every author to `(surname, first_initial)` and compute Jaccard author overlap to confirm fuzzy title matches.
   - **Result**: The duplicate is merged into one canonical paper with all sources listed (e.g., `["OpenAlex", "arXiv"]`). On 80 planted pairs: **F1 = 0.9873** (vs. `0.40` for exact DOI/arXiv only).

3. **Citation Graph & PageRank (`papers/citation_graph.py`)**
   - **Concept**: Papers cited by many important papers are more authoritative.
   - **How it works**: Build a directed graph `NetworkX DiGraph` where an edge `A → B` means paper A cites paper B. Run **PageRank** (`alpha = 0.85`), normalize to `[0, 1]`, and blend (60% subgraph PageRank + 40% log-normalized global citation count).

4. **Hybrid Unified Search (`unified_search/search_service.py`)**
   - Combines three signals for every external paper:
     $$\text{Relevance} = 0.35 \cdot \text{Lexical (Postgres FTS)} + 0.50 \cdot \text{Semantic (pgvector Cosine)} + 0.15 \cdot \text{PageRank}$$
   - **Smart detail**: Multi-word queries use **OR-tokenized** PostgreSQL `SearchQuery` so `ts_rank` scores partial matches cleanly instead of returning 0 results when one word is missing.
   - **Result**: **NDCG@10 jumps from `0.2246` (Keyword baseline) → `0.4168` (+85.6%)** and **MRR jumps from `0.3650` → `0.7122` (+95.1%)**.

---

### B. F6 — Recommendations (Deep, Clear Explanation for Viva!)

Our recommendation engine (`recommendations/services.py`) solves **four distinct recommendation problems** using **four complementary Data Mining algorithms**:

#### 1. Content-Based Filtering (Using Dense Embeddings)
- **Idea**: *"Recommend papers whose meaning matches what you already read and care about."*
- **How it works**:
  - Build a **User Interest Vector** (384 dimensions) by taking the weighted average of:
    - Mean embedding of the papers the user already saved (`0.65` weight).
    - Embedding of the user's profile interests & followed topics (`0.35` weight).
  - Compute **cosine similarity** between this user vector and every unsaved library paper's embedding.
- **Strength**: Works even for newly uploaded papers with few saves; captures topic meaning.
- **Limitation alone**: Many academic papers share broad wording, so content alone lacks community wisdom.

#### 2. Collaborative Filtering (User-Based Cosine Similarity)
- **Idea**: *"Find researchers whose saved libraries overlap with yours, and recommend papers they saved that you haven't read yet."*
- **How it works**:
  - Represent each user as a binary vector of saved papers (the user–item interaction matrix).
  - For target user $u$ and every other user $v$, compute cosine similarity:
    $$\text{sim}(u, v) = \frac{|S_u \cap S_v|}{\sqrt{|S_u|} \cdot \sqrt{|S_v|}}$$
  - Score every candidate paper $i$ not yet saved by $u$ by summing $\text{sim}(u, v)$ across all neighbors $v$ who saved $i$, then normalize to `[0, 1]`.
- **Strength**: Captures hidden departmental reading habits and seminar lists that keywords miss!

#### 3. Association Rule Mining — FP-Growth (`mlxtend`) for *"Members Who Saved This Also Saved"*
- **Idea**: Market-basket analysis applied to research libraries! Each member's set of saved papers is a "shopping basket." If many members who save Paper A also save Paper B, mine the rule $A \Rightarrow B$.
- **Why FP-Growth instead of Apriori?**: Apriori scans the database repeatedly and generates huge candidate sets. **FP-Growth** compresses all baskets into a single **FP-Tree** in just 2 passes and mines frequent itemsets directly — much faster and cleaner.
- **The 3 Key Metrics to Quote in Viva**:
  - **Support** $P(A \cup B)$: Fraction of all users who saved both A and B.
  - **Confidence** $P(B \mid A) = \frac{\text{Support}(A, B)}{\text{Support}(A)}$: Probability a member saves B given they saved A.
  - **Lift** $= \frac{\text{Confidence}(A \Rightarrow B)}{P(B)}$: How much *more likely* A and B appear together than by random chance! (`Lift > 1` means genuine positive association; `Lift = 3.8x` means nearly 4× stronger than chance!)
- **In our app**: Mined **3,761 pairwise rules** (average lift **3.80x**, average confidence **55.8%**), displayed directly on `/library/resource/<id>/` with co-save count, Lift, and Confidence badges, AND used as a boost inside our hybrid paper recommender!

#### 4. Hybrid Blending + Cold-Start Handling
- **For returning users with history**:
  $$\text{Score} = 0.45 \cdot \text{Content} + 0.30 \cdot \text{Collaborative Filtering} + 0.15 \cdot \text{FP-Growth Boost} + 0.10 \cdot \text{Popularity}$$
- **For Cold-Start users (brand-new users with 0 saves)**:
  - Collaborative filtering and FP-Growth have no history for them!
  - So we automatically switch to `0.70 * Profile/Topic Semantic Similarity + 0.30 * Popularity`, and if even the profile is empty, we fall back to **most-saved papers in their department / university**.
- **Evaluation Proof (Chronological 80/20 Holdout Split across 54 users)**:
  - Why chronological split? We train on each user's *first 80%* of saves and test whether we predict their *future 20%* of saves — no data leakage!
  - Popularity Baseline: `NDCG@10 = 0.1763`, `HitRate@10 = 66.7%`
  - Collaborative Filtering alone: `NDCG@10 = 0.3236`, `HitRate@10 = 92.6%`
  - **Our Hybrid (Content + CF + FP-Growth)**: **`NDCG@10 = 0.3611` (+105% vs Popularity)**, **`HitRate@10 = 98.15%`**!
  - Cold-start users (5 zero-history users): Top-5 topic relevance jumps from **64% → 72%**.

#### 5. Researcher Recommendations via Louvain Community Detection (`NetworkX`)
- **Idea**: Recommend colleagues to follow — especially **cross-department collaborators** who share research interests!
- **How it works**:
  - Build a weighted undirected researcher graph where edge weights combine: Follows (`+2.0`), Discussion comments (`+1.5`), Co-saved papers (`+1.0`), Shared topics (`+0.8`).
  - Run **Louvain Community Detection** (`nx.community.louvain_communities`), which maximizes graph **modularity** to discover organic research clusters (found **3 major communities** across 67 researchers & 1,810 edges).
  - Rank unfollowed candidates by semantic profile similarity + shared topics + shared saves + **community membership bonus** — highlighting members in the same community from *different* departments as `"Cross-department collaborator"`.

---

### C. F7 — Trends Analysis & Anomaly Monitoring (Deep, Clear Explanation for Viva!)

`trends/services.py` treats platform activity (`ActivityEvent`: views, searches, saves, posts, comments, upvotes) as a **time-ordered event stream** and solves **three classic Data Mining tasks**:

#### 1. Sliding Window Trend Analysis
- **Idea**: Research trends change over time — counting all-time totals only shows old popular topics, not what is hot *right now*.
- **How it works**:
  - Define a **recent sliding window** of the last **14 days** ($W_0$).
  - Slide back across **10 prior non-overlapping 14-day baseline windows** ($W_1, W_2, \dots, W_{10}$, covering ~5 months of history).
  - For each topic $t$, compute:
    - Current count $c_t$ in $W_0$
    - Historical baseline mean $\mu_t$ and standard deviation $\sigma_t$ across $W_1 \dots W_{10}$
    - Growth rate $(\%) = \frac{c_t - \mu_t}{\mu_t} \times 100$

#### 2. Count-Min Sketch (Stream Mining Sketch)
- **Idea**: In high-volume real-time streams (millions of tags/queries), keeping an exact hash map of every item takes too much memory. A **Count-Min Sketch (CMS)** estimates frequencies in fixed, tiny memory!
- **How it works**:
  - A 2D counter grid of `depth = 4` rows × `width = 256` columns.
  - When a topic event arrives, hash it with 4 independent Blake2b hash functions (`row 0..3`) and increment those 4 cells.
  - To query the topic's count, look up all 4 cells and take the **`min()`**!
- **Key Property to Know for Viva**: Count-Min Sketch **never underestimates** (collisions can only add to counts), and taking the `min` minimizes over-counting error. On `/trends/`, we show both the **Exact Count** and the **Count-Min Sketch Estimate** side-by-side (mean relative error = `0.0000`).

#### 3. Topic Spike Detection (Z-Score Burst Alerts) — & Our Cool Spam-Filtering Discovery!
- **How it works**:
  - Compute the standardized burst **Z-score**:
    $$z_t = \frac{c_t - \mu_t}{\max(\sigma_t, \sqrt{\max(\mu_t, 1)}, 2.0)}$$
  - Trigger a red **SPIKE ALERT** when $z_t \ge 3.0$, $c_t \ge 15$, and growth $\ge 100\%$.
- **Crucial Insight (Great Talking Point for Viva!)**:
  - When we first ran spike detection on the **raw unfiltered stream**, we got **Precision = 0.60, F1 = 0.75** — 2 false spike alerts popped up!
  - **Why?** Our planted spam/bot accounts had flooded posts and automated scrape views in those 2 topics during the last 10 days, artificially inflating their counts!
  - **Our Fix**: Run the **Anomaly Detector first**, exclude events from high-severity flagged spam accounts, and *then* run the sliding-window Z-score spike detector.
  - **Result**: False spikes dropped from 2 → **0**, lifting Spike Detection from **F1 = 0.75 → F1 = 1.00** (catching all 3 planted spikes: *Cybersecurity*, *Biotechnology*, *Quantum & Applied Math* with 0 false positives)!

#### 4. Spam & Abnormal Activity Detection (Isolation Forest + Behavioral Features)
- **Idea**: Spammers and bots behave very differently from real students/faculty in *how fast* and *how repetitively* they act.
- **Step 1 — Feature Engineering (8 behavioral features per user)**:
  1. `total_posts`
  2. `max_posts_24h` (burstiness in any sliding 24-hour window)
  3. `max_posts_1h` (extreme rapid posting)
  4. `duplicate_post_ratio` (fraction of the user's own posts that have Jaccard token similarity ≥ 0.65 with another post — catches copy-paste spammers!)
  5. `total_comments`
  6. `max_comments_24h` (comment flooding)
  7. `total_events`
  8. `max_events_24h` (automated scraping / velocity spikes)
- **Step 2 — Isolation Forest (`scikit-learn`)**:
  - Standardize features with `StandardScaler`, then train an **Isolation Forest** (`150` random decision trees).
  - **How Isolation Forest works in 1 sentence**: Normal points sit in dense clusters and take many random splits to isolate, while **anomalies/spammers sit far away and get isolated in very few splits (short path length)**!
- **Step 3 — Explainability for Admins**:
  - Combine the Isolation Forest anomaly score with statistical Z-score rules so the Admin Monitoring table on `/trends/` explains *exact human-readable evidence* (e.g., *"93% repetitive/duplicate posts; Posting burst (15 posts in 24h)"*) and lets admins mark flags as **Reviewed** or **Dismissed**.
- **Result**: **5/5 planted spam accounts detected, 0 false positives (Precision = 1.00, Recall = 1.00, F1 = 1.00)**.

---

### D. F8 — "Sutra" Research Assistant (Retrieval-Augmented Generation — RAG)

- **Problem**: Standard LLMs hallucinate fake paper titles or cannot see private/internal university library papers.
- **How Sutra Works (`research_assistant/services.py`)**:
  1. **Chunking & Indexing**: Split uploaded PDF text (from MinIO `processed/*.json`) and external paper abstracts into **1,978 overlapping ~900-char `DocumentChunk` passages**, each embedded with `all-MiniLM-L6-v2` into `pgvector`.
  2. **Hybrid Diverse Retrieval**: Embed the user's question → fetch top-24 nearest chunks via `CosineDistance` → rerank using `0.75 * semantic + 0.25 * keyword_overlap` (+ slight boost for Chanakya Library items) → deduplicate by paper title so top-6 passages come from 6 distinct sources.
  3. **Grounded Answer Generation**:
     - If a local **Ollama** LLM is running (`http://127.0.0.1:11434`), Sutra prompts it with strict instructions to cite `[1]..[6]` only from the retrieved passages.
     - Otherwise (default zero-setup laptop mode), Sutra runs our **Extractive MMR (Maximal Marginal Relevance) Synthesizer**: scores every sentence in the retrieved passages against the question embedding, selects 4–5 diverse, non-redundant key sentences via MMR ($\lambda = 0.72$), and attaches exact inline `[k]` citations.
  4. **Verifiability**: Every retrieved passage is shown alongside the answer (and clickable in the floating **Sutra** bottom-right drawer) so the researcher can verify every sentence.
- **Evaluation (12 domain questions)**: **Retrieval Recall@5 = 83.3%**, **MRR = 0.4222**, **Citation Grounding Rate = 100%**, average latency **1.64s on CPU**.

---

### E. F9 — Institutional Analytics Dashboard (Data Warehousing & OLAP)

- **Dimensional Modeling — Star Schema (`institutional_analytics/warehouse.py`)**:
  - **2 Fact Tables**:
    - `fact_activity.parquet` (14,196 rows): Every platform event with foreign keys to Date, Member, Department, Topic, Resource, plus event type & engagement weight.
    - `fact_collaboration.parquet` (3,994 rows): Every member-to-member follow, comment-on-post, and upvote with `source_dept_id` and `target_dept_id`.
  - **5 Dimension Tables**: `dim_date`, `dim_department`, `dim_member`, `dim_topic`, `dim_resource`.
  - All 7 Parquet files are written locally to `warehouse/` and mirrored to MinIO (`warehouse/`).
- **DuckDB OLAP Engine (`institutional_analytics/olap_queries.py`)**:
  - Runs SQL queries directly over the Parquet files (`read_parquet(...)`) to produce:
    1. Monthly stacked engagement trends (Views/Searches, Saves, Discussions).
    2. Research activity by department over time.
    3. **Cross-Department Collaboration Matrix** & top cross-department bridges.
    4. Most saved & most discussed papers.
    5. **4-Level Interactive Drill-Down**: Click **University → Department → Topic → Member** to slice down from campus KPIs to an individual researcher's event mix.
    6. **Live Evaluation Benchmarks** panel reading `evaluation/results.json`.
- **Hierarchical Clustering of Research Topics**:
  - Runs **Ward Agglomerative Hierarchical Clustering** (`scipy.cluster.hierarchy.linkage`) on the 384-dim embeddings of all 13 topics to automatically group them into interdisciplinary macro-clusters stored in `dim_topic.parquet`.

---

## 5. Master Evaluation Summary Table (Memorize These Headline Gains!)

Reproducible anytime with: `python manage.py run_evaluations`

| Feature | Baseline Method | Our Intelligent Method | Baseline Score | Our Score | Improvement |
|---|---|---|---|---|---|
| **F5 Unified Search** (24 queries) | Keyword FTS | **Hybrid + Citation PageRank** | NDCG@10 = `0.2246`<br>MRR = `0.3650` | **NDCG@10 = `0.4168`**<br>**MRR = `0.7122`** | **+85.6% NDCG**<br>**+95.1% MRR** |
| **F5 Deduplication** (80 planted pairs) | Exact DOI / arXiv | **MinHash + LSH + Author ER** | F1 = `0.4000`<br>Recall = `0.2500` | **F1 = `0.9873`**<br>**Recall = `0.9750`** | **+0.587 F1**<br>(39/40, 0 FP) |
| **F6 Recommendations** (54 users, 80/20 split) | Popularity | **Hybrid (Content + CF + FP-Growth)** | NDCG@10 = `0.1763`<br>Hit@10 = `66.7%` | **NDCG@10 = `0.3611`**<br>**Hit@10 = `98.2%`** | **+104.8% NDCG**<br>**+31.5% Hit@10** |
| **F6 Cold-Start** (5 new users) | Popularity | **Profile + Dept Hybrid** | Topic Match@5 = `0.64` | **Topic Match@5 = `0.72`** | **+12.5%** |
| **F7 Topic Spikes** (3 planted spikes) | Raw Stream Z-score | **Spam-Filtered Sliding Window** | F1 = `0.75` (2 FPs) | **F1 = `1.00` (0 FPs)** | **Eliminated spam FPs** |
| **F7 Spam Accounts** (5 planted spammers) | Rule Baseline | **Isolation Forest + Behavioral** | F1 = `1.00` | **F1 = `1.00` (5/5, 0 FP)** | Explains multi-signal anomalies |
| **F7 Count-Min Sketch** | Exact Counts | **CMS (`w=256, d=4`)** | — | **Mean Rel Error = `0.0000`** | Sub-linear stream sketch |
| **F8 Sutra RAG** (12 questions) | — | **pgvector + Extractive MMR RAG** | — | **Recall@5 = `0.8333`**<br>**Citation Rate = `100%`** | Zero hallucination, `1.64s` CPU |

---

## 6. Top 10 Expected Viva Questions & Crisp Answers

1. **Q: Why use a Star Schema + Parquet + DuckDB when you already have PostgreSQL?**  
   **A**: PostgreSQL is an OLTP row-store optimized for single-user writes (creating posts, saving papers). Institutional analytics (F9) scans thousands of events across dimensions (`GROUP BY department, month, topic`). A **Star Schema** simplifies joins, **Parquet** stores columns contiguously for fast compression and column pruning, and **DuckDB** runs vectorized OLAP SQL directly over Parquet without slowing down the live web database.

2. **Q: Why did you choose MinHash + LSH instead of checking every pair of titles?**  
   **A**: Comparing every paper against every other paper is $O(N^2)$, which doesn't scale as the corpus grows. MinHash compresses title shingles into a 128-integer signature approximating Jaccard similarity, and LSH hashes signature bands into buckets so we only inspect likely near-duplicate candidates in near-constant time.

3. **Q: Why does your Hybrid Recommender beat both Content-Based alone and Popularity alone?**  
   **A**: Popularity recommends the same top papers to everyone regardless of department. Content-based embeddings alone struggle when many papers share generic academic vocabulary (`NDCG@10 = 0.0616`). Combining **Content + Collaborative Filtering (`0.3236`) + FP-Growth rules** captures both semantic relevance and real departmental co-saving communities, pushing `NDCG@10` to **`0.3611`** and `HitRate@10` to **`98.15%`**.

4. **Q: Explain Support, Confidence, and Lift in FP-Growth.**  
   **A**: Support is how often two papers are saved together overall. Confidence is the probability of saving Paper B given Paper A was saved. **Lift** divides Confidence by Paper B's baseline popularity — a Lift > 1 (our average is **3.80x**) proves the co-save isn't just because Paper B is popular, it's a genuine relationship!

5. **Q: How do you handle a brand-new user (Cold-Start Problem)?**  
   **A**: When a user has zero saved papers, CF and FP-Growth cannot run. Our recommender detects empty history and uses their **profile topic/interest embedding (`70%`) + department/university popularity (`30%`)**, achieving `72%` top-5 topic relevance vs. `64%` for pure popularity.

6. **Q: How does your Trend Spike Detector avoid false alarms from spam bots?**  
   **A**: On the raw stream, planted spam bursts caused 2 false topic spikes (`F1 = 0.75`). By running our **Isolation Forest anomaly detector first** and filtering out high-severity flagged spam accounts before sliding-window Z-score calculation, spike precision jumped to **100% (`F1 = 1.00`)**.

7. **Q: Why did you use Isolation Forest instead of just a fixed rule like `posts > 10`?**  
   **A**: A single static threshold misses stealthier multi-dimensional anomalies (like automated view scraping or comment flooding combined with copy-paste duplicates). Isolation Forest learns the normal distribution across all 8 behavioral features simultaneously and isolates outliers with short tree path lengths, while our behavioral rules attach human-readable evidence for admins.

8. **Q: What happens in Sutra (F8) if Ollama is not installed on the lab computer?**  
   **A**: Sutra checks `OLLAMA_URL` with a fast 1.5s probe. If Ollama isn't running, it automatically switches to our offline **Extractive MMR RAG** engine, which selects the most relevant, non-redundant sentences from the retrieved `pgvector` passages and cites them inline `[1]..[6]`. That guarantees **100% citation grounding and zero hallucination** on any CPU laptop.

9. **Q: How did you evaluate features when university activity is synthetic?**  
   **A**: Our 716 scholarly papers and 14,000 citation links are **real** OpenAlex/arXiv/RSS records. For university activity, our deterministic generator (`seed_synthetic_data.py`) plants known ground truth into `evaluation/ground_truth.json` (80 duplicate/non-duplicate pairs, 5 spam accounts, 3 topic spikes, 5 cold-start users, 12 domain query sets) and uses a **chronological 80/20 split** for recommendations so future saves are never leaked into training.

10. **Q: What changes are needed to deploy this for real Chanakya University students?**  
    **A**: **Zero database schema changes** — delete `@synth.chanakya.edu.in` users, keep the real external papers, connect Django auth to Chanakya University SSO, put Django behind Gunicorn + Nginx, and run `run_scheduled_ingestion --once` nightly via cron.

---

## 7. Live 5-Minute Demo Walkthrough Order

1. **Home (`/`)**: Show the glassy Chanakya campus hero, clickable directory cards, and the animated **Sutra** avatar in the bottom-right.
2. **Unified Search (`/search/?q=cybersecurity+anomaly+detection`)**: Show all **4 panels** in one view, point out merged sources badges & PageRank scores, switch between `Keyword Only` vs. `Hybrid + PageRank`, and click `+ Save to Library`.
3. **Library Detail (`/library/resource/<id>/`)**: Show **"Members Who Saved This Also Saved"** with FP-Growth **Lift & Confidence** badges.
4. **Dashboard (`/accounts/dashboard/`)**: Show F6 personalized paper recommendations & Louvain cross-department member recommendations.
5. **Trends (`/trends/`)**: Show the 3 **Active Topic Spike Alerts**, Exact vs. Count-Min Sketch counts, and the **Admin Spam Flags** table with Isolation Forest evidence.
6. **Sutra (bottom-right floating avatar → Full View `/assistant/`)**: Ask a live research question and show inline `[1]..[4]` citations + verifiable passages.
7. **Institutional Analytics (`/analytics/`)**: Show DuckDB over Parquet Star Schema, click through the **4-level University → Department → Topic → Member drill-down**, show the Cross-Department Matrix, Ward Topic Clusters, and scroll down to the **Live Quantitative Evaluation Tables**!
