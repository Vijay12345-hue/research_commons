# Chanakya Research Commons

**Data Mining & Warehousing Mini-Project — School of Engineering, Chanakya University, Bangalore (V Semester B.Tech., 2026–27)**

Chanakya Research Commons is a full-stack university research discovery, shared library, discussion, and analytics platform. Members can search any research topic in a single unified view returning **(1) deduplicated external scholarly papers**, **(2) items saved in the Chanakya Library**, **(3) university researchers working in that area**, and **(4) related discussions**, backed by an end-to-end Lakehouse data layer and quantitatively evaluated Data Mining & Warehousing algorithms.

---

## System Architecture

```text
+---------------------------------------------------------------------------------+
|                         DJANGO 6 FULL-STACK WEB APP                             |
|  F1 Accounts | F2 Discussions | F3 Library | F5 Unified Search (4 Panels)       |
|  F6 Recommendations | F7 Trends & Monitoring | F8 AI Assistant | F9 Analytics   |
+---------------------------------------+-----------------------------------------+
                                        |
        +-------------------------------+-------------------------------+
        v                               v                               v
+-------------------+         +--------------------+          +-------------------+
|   MinIO Data Lake |         | PostgreSQL 16 +    |          | DuckDB + Parquet  |
|   (Object Store)  |   ELT   | pgvector (384-dim) |   ETL    |   Star Schema     |
| - raw/external/*  | ------> | - ExternalPaper    | -------> | - fact_activity   |
| - raw/<sha256>.pdf|         | - PaperCitation    |          | - fact_collab     |
| - metadata/*.json |         | - ResearchResource |          | - dim_date        |
| - processed/*.json|         | - DocumentChunk    |          | - dim_department  |
| - warehouse/*.parq|         | - ActivityEvent    |          | - dim_member      |
+-------------------+         | - AssociationRule  |          | - dim_topic       |
                              +--------------------+          | - dim_resource    |
                                                              +-------------------+
```

---

## Implemented Subsystems (F1–F9)

| ID | Subsystem | Key Data Mining / Warehousing Techniques | App / URL |
|---|---|---|---|
| **F1** | Accounts & Profiles | Roles (`student`, `faculty`, `researcher`, `admin`), School/Dept hierarchy, topics, member & topic follows | `accounts/` (`/accounts/`) |
| **F2** | Posts & Discussions | Tagged posts, library paper attachments, nested replies, upvotes, personalized feeds | `discussions/` (`/discussions/`) |
| **F3** | Shared Library | Save by PDF upload, URL, DOI (Crossref), arXiv ID, or 1-click from search; collections, private notes, university save counts, FP-Growth "Also Saved" | `research_library/` (`/library/`) |
| **F4** | External Ingestion | OpenAlex (abstracts + citation links) + arXiv + curated RSS feeds → raw JSON/XML in MinIO → incremental watermark batches → PostgreSQL + embeddings | `papers/` (`/papers/`) |
| **F5** | Unified Search | Single-box **4-panel view**; Keyword FTS vs. `pgvector` Semantic (`all-MiniLM-L6-v2`) vs. **Hybrid + NetworkX Citation PageRank**; **MinHash + LSH + Author Entity Resolution** | `unified_search/` (`/search/`) |
| **F6** | Recommendations | **Hybrid Content (embeddings) + User-Based Collaborative Filtering + FP-Growth (`mlxtend`)**; **Louvain Community Detection (`NetworkX`)** for people; profile/dept cold-start | `recommendations/` (Dashboard & Library Detail) |
| **F7** | Trends & Monitoring | 14-day **Sliding Window** + **Count-Min Sketch** heavy hitters + spam-filtered **Z-score Spike Alerts**; **Isolation Forest (`scikit-learn`) + behavioral** spam/anomaly console | `trends/` (`/trends/`) |
| **F8** | Research Assistant | Hybrid dense+lexical passage retrieval over `DocumentChunk` (`pgvector`); auto-detects local **Ollama** LLM with built-in **Grounded Extractive MMR RAG** fallback and inline `[k]` citations | `research_assistant/` (`/assistant/`) |
| **F9** | Institutional Analytics | Dimensional **Star Schema** exported to **Parquet** (local + MinIO) queried with **DuckDB**; Chart.js dashboards, cross-dept matrix, **4-level University → Dept → Topic → Member drill-down**, **Ward Hierarchical Topic Clustering** | `institutional_analytics/` (`/analytics/`) |

---

## Local Setup & Installation

All components use **100% free and open-source software** and run locally on a standard laptop/lab machine (CPU only).

### Prerequisites
- Python 3.11+ (tested on Python 3.13)
- Docker Desktop (for PostgreSQL 16 + `pgvector` and MinIO)
- *(Optional)* [Ollama](https://ollama.com/) with `llama3.2:3b` for generative F8 answers (the app works completely offline without Ollama via its grounded extractive MMR RAG engine)

### 1. Clone & Configure Environment

```bash
git clone <your-repo-url>
cd research-commons
copy .env.example .env   # On Linux/macOS: cp .env.example .env
```

Edit `.env` to set your local `DJANGO_SECRET_KEY`, `POSTGRES_PASSWORD`, and `MINIO_ROOT_PASSWORD` / `MINIO_SECRET_KEY`. **Never commit `.env` to Git.**

### 2. Start Infrastructure (PostgreSQL + pgvector & MinIO)

```bash
docker compose up -d
```

Verify containers are healthy:
```bash
docker ps
```
- PostgreSQL (`pgvector/pgvector:pg16`): `127.0.0.1:5433`
- MinIO S3 API / Console: `127.0.0.1:9000` / `http://127.0.0.1:9001`

### 3. Create Virtual Environment & Install Dependencies

```powershell
python -m venv .venv-dmw
.\.venv-dmw\Scripts\Activate.ps1
pip install -r requirements.txt
```

### 4. Apply Database Migrations & Create Admin User

```bash
python manage.py migrate
python manage.py createsuperuser
```

---

## Data Pipeline & Reproducing All Evaluation Results

Follow these exact commands in order to populate the external scholarly corpus, generate synthetic Chanakya University activity with planted ground truth, build the Parquet star schema, and reproduce every quantitative evaluation number:

### Step 1: Ingest ≥ 500 Open-Access Papers & Citations (F4)
Fetches papers from **OpenAlex** (with `referenced_works` citation edges), **arXiv**, and curated **RSS feeds**, archives immutable raw payloads in MinIO (`raw/external/`), deduplicates via **MinHash + LSH**, generates 384-dim embeddings, and runs **NetworkX PageRank**:

```bash
python manage.py ingest_external_sources --per-openalex 55 --per-arxiv 20 --full
```

For scheduled incremental refreshes (without reprocessing everything):
```bash
python manage.py run_scheduled_ingestion --once
# Or run continuously every 60 minutes:
python manage.py run_scheduled_ingestion --interval-minutes 60
```

### Step 2: Generate Synthetic University Activity + Planted Ground Truth
Creates 64 realistic synthetic members across 10 Chanakya departments (6 schools), ~192 curated library items, >2,200 posts & comments, >14,000 save/view/search/discussion events across 6+ months, 5 planted spam accounts, 3 planted topic spikes, and 80 planted duplicate/non-duplicate pairs recorded in `evaluation/ground_truth.json`. Also runs batch embeddings, RAG chunking, FP-Growth, Louvain communities, trend/anomaly detection, and Parquet warehouse export:

```bash
python manage.py seed_synthetic_data --reset
```

> **Note on Production Replacement**: All synthetic accounts use the `@synth.chanakya.edu.in` domain and write to the exact same operational tables as real users — replacing synthetic data with real university users requires **zero schema changes**.

### Step 3: Reproduce All Quantitative Evaluations
Runs all benchmark experiments comparing intelligent methods against baselines and writes `evaluation/results.json` and `evaluation/REPORT_TABLES.md`:

```bash
python manage.py run_evaluations
```

### Step 4: Run Unit Tests & Launch the Web Application

```bash
python manage.py test papers trends
python manage.py runserver
```

#### Optional: Expose Locally on a Public `https://` Link (Cloudflare Quick Tunnel)
Make sure Docker Desktop is running, then launch both Django and a free Cloudflare `https://...trycloudflare.com` tunnel in one command:
```powershell
.\start_https_tunnel.ps1
```

Open **http://127.0.0.1:8000/** and explore:
- `/search/` — F5 4-Panel Unified Search (`Hybrid + PageRank` vs `Semantic` vs `Keyword`)
- `/library/` & `/library/resource/<id>/` — F3 Library + F6 FP-Growth "Members Who Saved This Also Saved"
- `/accounts/dashboard/` — F6 Personalized Paper & Researcher Recommendations
- `/discussions/` — F2 Discussions, Nested Replies, Upvotes & Feeds
- `/trends/` — F7 Sliding-Window Trends, Spike Alerts & Admin Spam Monitoring
- `/assistant/` — F8 Citation-Grounded RAG Research Assistant
- `/analytics/` — F9 Admin Institutional Analytics Dashboard (DuckDB over Parquet Star Schema + Live Evaluation Results)

---

## Summary of Latest Reproduced Evaluation Results

See [`evaluation/REPORT_TABLES.md`](evaluation/REPORT_TABLES.md) and [`TECHNICAL_REPORT.md`](TECHNICAL_REPORT.md) for complete breakdowns:

- **F5 Unified Search (24 queries)**: Hybrid + PageRank achieves **P@5 = 0.4417**, **MRR = 0.7122**, **NDCG@10 = 0.4168** vs. Keyword FTS baseline (**P@5 = 0.2417**, **MRR = 0.3650**, **NDCG@10 = 0.2246**).
- **F5 Near-Duplicate & Entity Resolution (80 planted pairs)**: MinHash + LSH + Author ER achieves **F1 = 0.9873** (Precision 1.00, Recall 0.975) vs. Exact DOI/arXiv baseline (**F1 = 0.4000**, Recall 0.25).
- **F6 Paper Recommendations (54 users, chronological 80/20 split)**: Hybrid Content + CF + FP-Growth achieves **HitRate@10 = 98.15%**, **NDCG@10 = 0.3611** vs. Popularity baseline (**HitRate@10 = 66.67%**, **NDCG@10 = 0.1763**); 3,761 FP-Growth rules mined (avg lift 3.80x).
- **F7 Trends & Anomaly Monitoring**: Spam-filtered sliding-window spike detector achieves **F1 = 1.00** (up from 0.75 on raw unfiltered stream); Isolation Forest + behavioral spam detector achieves **F1 = 1.00** (5/5 spam accounts, 0 false positives); Count-Min Sketch mean relative error = **0.0000**.
- **F8 Research Assistant (RAG)**: **Retrieval Recall@5 = 0.8333**, **MRR = 0.4222**, **Citation Grounding Rate = 1.0000**, avg latency **1.64 s** on CPU.
