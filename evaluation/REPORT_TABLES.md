# Chanakya Research Commons — Quantitative Evaluation Results

Reproduce with: `python manage.py run_evaluations`

## 1. F5 Unified Search (Keyword vs. Semantic vs. Hybrid + PageRank)

| Method | Queries | P@5 | P@10 | R@10 | MRR | NDCG@10 |
|---|---:|---:|---:|---:|---:|---:|
| Keyword FTS (Baseline) | 24 | 0.2417 | 0.2292 | 0.0917 | 0.3650 | 0.2246 |
| Semantic Only (pgvector) | 24 | 0.3417 | 0.2917 | 0.1167 | 0.5904 | 0.3251 |
| Hybrid (Lexical+Semantic) | 24 | 0.3333 | 0.2750 | 0.1100 | 0.5316 | 0.3020 |
| Hybrid + PageRank (Ours) | 24 | 0.4417 | 0.3792 | 0.1517 | 0.7122 | 0.4168 |

## 2. F5 Near-Duplicate Detection & Entity Resolution (80 Planted Pairs)

| Method | TP | FP | FN | Precision | Recall | F1 |
|---|---:|---:|---:|---:|---:|---:|
| Exact DOI/arXiv (Baseline) | 10 | 0 | 30 | 1.0000 | 0.2500 | 0.4000 |
| MinHash + LSH + Author ER (Ours) | 39 | 0 | 1 | 1.0000 | 0.9750 | 0.9873 |

## 3. F6 Paper Recommendations (Chronological 80/20 Holdout Split)

| Method | Users | P@5 | R@10 | HitRate@10 | NDCG@10 |
|---|---:|---:|---:|---:|---:|
| Popularity (Baseline) | 54 | 0.1037 | 0.2077 | 0.6667 | 0.1763 |
| Content-Based (Embeddings) | 54 | 0.0407 | 0.0883 | 0.3704 | 0.0616 |
| Collaborative Filtering | 54 | 0.2333 | 0.3698 | 0.9259 | 0.3236 |
| Hybrid Content+CF+FP-Growth (Ours) | 54 | 0.2667 | 0.4244 | 0.9815 | 0.3611 |

- **Cold-Start Topic Match@5** (5 zero-history users): Popularity Baseline = `0.64` vs. Hybrid Profile-Aware = `0.72`
- **FP-Growth Association Rules**: `3761` rules mined (avg lift = `3.801`, avg confidence = `0.558`)

## 4. F7 Trends, Spike Alerts & Spam Anomaly Detection

| Detector | TP | FP | FN | Precision | Recall | F1 |
|---|---:|---:|---:|---:|---:|---:|
| Spike Detector: Raw Stream (Baseline) | 3 | 2 | 0 | 0.6000 | 1.0000 | 0.7500 |
| Spike Detector: Spam-Filtered Sliding Window (Ours) | 3 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 |
| Spam Detector: Rule Baseline | 5 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 |
| Spam Detector: Isolation Forest + Behavioral (Ours) | 5 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 |

- **Count-Min Sketch (w=256, d=4) Mean Relative Error**: `0.0`

## 5. F8 Research Assistant (RAG)

- **Backend**: `extractive_mmr_rag` (12 domain research questions)
- **Retrieval Hit@5 (Recall@5)**: `0.8333`
- **Retrieval MRR**: `0.4222`
- **Citation Grounding Rate**: `1.0`
- **Average End-to-End Latency**: `1638 ms`
