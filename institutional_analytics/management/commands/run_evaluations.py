import json
import math
import re
from collections import defaultdict
from pathlib import Path

import numpy as np
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand

from accounts.models import Profile
from papers.deduplication import normalize_arxiv_id, normalize_doi
from papers.ingestion_service import build_deduplicator_from_db
from papers.models import ExternalPaper
from recommendations.models import AssociationRule
from recommendations.services import get_paper_recommendations
from research_assistant.services import answer_research_question
from research_library.models import SavedResearchItem
from trends.models import TopicTrendSnapshot
from trends.services import run_anomaly_detection, run_trend_and_spike_detection
from unified_search.search_service import search_external_papers

User = get_user_model()


def _precision_at_k(ranked_ids, relevant_set, k):
    top = ranked_ids[:k]
    if not top:
        return 0.0
    return sum(1 for x in top if x in relevant_set) / k


def _recall_at_k(ranked_ids, relevant_set, k):
    if not relevant_set:
        return 0.0
    top = ranked_ids[:k]
    return sum(1 for x in top if x in relevant_set) / len(relevant_set)


def _mrr(ranked_ids, relevant_set):
    for idx, item in enumerate(ranked_ids, start=1):
        if item in relevant_set:
            return 1.0 / idx
    return 0.0


def _ndcg_at_k(ranked_ids, relevant_set, k):
    top = ranked_ids[:k]
    dcg = sum(1.0 / math.log2(idx + 1) for idx, item in enumerate(top, start=1) if item in relevant_set)
    ideal_hits = min(len(relevant_set), k)
    if ideal_hits == 0:
        return 0.0
    idcg = sum(1.0 / math.log2(idx + 1) for idx in range(1, ideal_hits + 1))
    return dcg / idcg


def _prf1(predicted_set, truth_set):
    tp = len(predicted_set & truth_set)
    fp = len(predicted_set - truth_set)
    fn = len(truth_set - predicted_set)
    prec = tp / (tp + fp) if (tp + fp) else 0.0
    rec = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) else 0.0
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": round(prec, 4),
        "recall": round(rec, 4),
        "f1": round(f1, 4),
    }


class Command(BaseCommand):
    help = (
        "Run reproducible quantitative evaluations across F5 (Search & Deduplication), "
        "F6 (Recommendations & Cold-Start & FP-Growth), F7 (Spikes, CMS & Spam), and F8 (RAG). "
        "Outputs evaluation/results.json and evaluation/REPORT_TABLES.md."
    )

    def handle(self, *args, **options):
        eval_dir = Path(getattr(settings, "EVALUATION_DIR", settings.BASE_DIR / "evaluation"))
        gt_path = eval_dir / "ground_truth.json"
        if not gt_path.exists():
            self.stderr.write(
                self.style.ERROR("evaluation/ground_truth.json not found. Run `python manage.py seed_synthetic_data` first.")
            )
            return

        gt = json.loads(gt_path.read_text(encoding="utf-8"))
        results = {}

        # ==========================================================
        # 1. F5 UNIFIED SEARCH EVALUATION (4 MODES vs BASELINE)
        # ==========================================================
        self.stdout.write(self.style.NOTICE("Evaluating F5 Unified Search (Keyword vs Semantic vs Hybrid vs Hybrid+PageRank)..."))
        benchmarks = gt.get("search_rag_benchmarks", [])
        # Add natural-language paraphrase queries to test semantic understanding beyond exact keyword match
        paraphrase_map = {
            "Machine Learning": "training deep neural architectures for pattern recognition",
            "Artificial Intelligence": "autonomous reasoning and knowledge grounded language models",
            "Data Science": "discovering patterns in large analytical repositories",
            "Cybersecurity": "detecting malicious network attacks and securing computer systems",
            "Internet of Things": "connected embedded sensor devices computing at the edge",
            "Robotics": "self-navigating autonomous mechanical agents and path planning",
            "Renewable Energy": "clean solar power generation and intelligent electricity grids",
            "Signal Processing": "filtering and reconstructing physiological brain wave measurements",
            "Biotechnology": "gene editing molecular sequences and computational life sciences",
            "Economics & Public Policy": "macroeconomic governance and sustainable social development",
            "Management & Finance": "logistics optimization and corporate financial decision making",
            "Quantum & Applied Math": "qubits combinatorial optimization and mathematical networks",
        }
        eval_queries = []
        for b in benchmarks:
            rel_set = set(b["relevant_paper_ids"])
            eval_queries.append((b["query"], rel_set))
            if b["topic"] in paraphrase_map:
                eval_queries.append((paraphrase_map[b["topic"]], rel_set))

        search_modes = [
            ("Keyword FTS (Baseline)", "keyword"),
            ("Semantic Only (pgvector)", "semantic"),
            ("Hybrid (Lexical+Semantic)", "hybrid_no_pr"),
            ("Hybrid + PageRank (Ours)", "hybrid"),
        ]
        f5_search = {}
        for label, mode in search_modes:
            p5s, p10s, r10s, mrrs, ndcgs = [], [], [], [], []
            for q_text, rel_set in eval_queries:
                hits = list(search_external_papers(q_text, mode=mode, limit=15))
                ranked_ids = [p.id for p in hits]
                p5s.append(_precision_at_k(ranked_ids, rel_set, 5))
                p10s.append(_precision_at_k(ranked_ids, rel_set, 10))
                r10s.append(_recall_at_k(ranked_ids, rel_set, 10))
                mrrs.append(_mrr(ranked_ids, rel_set))
                ndcgs.append(_ndcg_at_k(ranked_ids, rel_set, 10))
            f5_search[label] = {
                "queries_tested": len(eval_queries),
                "precision_at_5": round(float(np.mean(p5s)), 4),
                "precision_at_10": round(float(np.mean(p10s)), 4),
                "recall_at_10": round(float(np.mean(r10s)), 4),
                "mrr": round(float(np.mean(mrrs)), 4),
                "ndcg_at_10": round(float(np.mean(ndcgs)), 4),
            }
        results["f5_search"] = f5_search

        # ==========================================================
        # 2. F5 DEDUPLICATION & ENTITY RESOLUTION EVALUATION
        # ==========================================================
        self.stdout.write(self.style.NOTICE("Evaluating F5 Deduplication (Exact DOI/arXiv vs MinHash+LSH+Author Resolution)..."))
        dedup_pairs = gt.get("planted_dedup_pairs", [])
        dedup_index = build_deduplicator_from_db()

        # Baseline: exact DOI / arXiv ID only
        exact_doi_map = {
            normalize_doi(p.doi): p.id for p in ExternalPaper.objects.exclude(doi="")
        }
        exact_arxiv_map = {
            normalize_arxiv_id(p.arxiv_id): p.id for p in ExternalPaper.objects.exclude(arxiv_id="")
        }

        truth_pos = {i for i, pair in enumerate(dedup_pairs) if pair["is_duplicate"]}
        exact_pred = set()
        lsh_pred = set()
        lsh_exact_target_hits = 0

        for idx, pair in enumerate(dedup_pairs):
            cand = pair["candidate"]
            nd = normalize_doi(cand.get("doi", ""))
            na = normalize_arxiv_id(cand.get("arxiv_id", ""))
            if (nd and nd in exact_doi_map) or (na and na in exact_arxiv_map):
                exact_pred.add(idx)

            matched_id, method, score = dedup_index.find_match(
                title=cand["title"],
                doi=cand.get("doi", ""),
                arxiv_id=cand.get("arxiv_id", ""),
                authors=cand.get("authors", []),
            )
            if matched_id is not None:
                lsh_pred.add(idx)
                if pair["is_duplicate"] and matched_id == pair["expected_canonical_id"]:
                    lsh_exact_target_hits += 1

        lsh_metrics = _prf1(lsh_pred, truth_pos)
        lsh_metrics["exact_canonical_accuracy"] = round(
            lsh_exact_target_hits / len(truth_pos), 4
        ) if truth_pos else 0.0

        results["f5_deduplication"] = {
            "Exact DOI/arXiv (Baseline)": _prf1(exact_pred, truth_pos),
            "MinHash + LSH + Author ER (Ours)": lsh_metrics,
        }

        # ==========================================================
        # 3. F6 RECOMMENDATIONS (CHRONOLOGICAL 80/20 HOLDOUT + COLD START + FP-GROWTH)
        # ==========================================================
        self.stdout.write(self.style.NOTICE("Evaluating F6 Recommendations (Chronological Holdout + Cold-Start + FP-Growth)..."))
        saves_by_user = defaultdict(list)
        for uid, rid, ts in SavedResearchItem.objects.order_by("saved_at").values_list(
            "user_id", "resource_id", "saved_at"
        ):
            saves_by_user[uid].append(rid)

        train_saves = {}
        test_saves = {}
        for uid, rids in saves_by_user.items():
            if len(rids) >= 6:
                split = max(1, int(len(rids) * 0.80))
                train_saves[uid] = set(rids[:split])
                test_saves[uid] = set(rids[split:])

        eval_users = list(User.objects.filter(id__in=list(train_saves.keys())))
        rec_modes = [
            ("Popularity (Baseline)", "popularity"),
            ("Content-Based (Embeddings)", "content"),
            ("Collaborative Filtering", "cf"),
            ("Hybrid Content+CF+FP-Growth (Ours)", "hybrid"),
        ]
        f6_recs = {}
        for label, mode in rec_modes:
            p5s, r10s, hits10, ndcgs = [], [], [], []
            for u in eval_users:
                truth = test_saves[u.id]
                recs = get_paper_recommendations(
                    user=u,
                    limit=10,
                    mode=mode,
                    override_saved_ids=train_saves[u.id],
                    all_saves_by_user=train_saves,
                )
                ranked = [r.id for r in recs]
                p5s.append(_precision_at_k(ranked, truth, 5))
                r10s.append(_recall_at_k(ranked, truth, 10))
                hits10.append(1.0 if any(x in truth for x in ranked[:10]) else 0.0)
                ndcgs.append(_ndcg_at_k(ranked, truth, 10))
            f6_recs[label] = {
                "users_evaluated": len(eval_users),
                "precision_at_5": round(float(np.mean(p5s)) if p5s else 0.0, 4),
                "recall_at_10": round(float(np.mean(r10s)) if r10s else 0.0, 4),
                "hit_rate_at_10": round(float(np.mean(hits10)) if hits10 else 0.0, 4),
                "ndcg_at_10": round(float(np.mean(ndcgs)) if ndcgs else 0.0, 4),
            }
        results["f6_recommendations"] = f6_recs

        # Cold-Start Evaluation (zero-history users)
        cold_ids = gt.get("cold_start_user_ids", [])
        cold_users = list(User.objects.filter(id__in=cold_ids))
        res_topics_map = defaultdict(set)
        for ep in ExternalPaper.objects.filter(library_resource__isnull=False).prefetch_related("topics"):
            for t in ep.topics.all():
                res_topics_map[ep.library_resource_id].add(t.id)

        cold_topic_prec_pop = []
        cold_topic_prec_ours = []
        for cu in cold_users:
            prof = Profile.objects.filter(user=cu).prefetch_related("topics").first()
            u_tids = set(prof.topics.values_list("id", flat=True)) if prof else set()
            if not u_tids:
                continue
            pop_recs = get_paper_recommendations(cu, limit=5, mode="popularity", override_saved_ids=set())
            our_recs = get_paper_recommendations(cu, limit=5, mode="hybrid", override_saved_ids=set())
            cold_topic_prec_pop.append(
                sum(1 for r in pop_recs if res_topics_map.get(r.id, set()) & u_tids) / max(1, len(pop_recs))
            )
            cold_topic_prec_ours.append(
                sum(1 for r in our_recs if res_topics_map.get(r.id, set()) & u_tids) / max(1, len(our_recs))
            )

        rules_qs = AssociationRule.objects.all()
        results["f6_cold_start_and_fpgrowth"] = {
            "cold_start_users": len(cold_users),
            "cold_start_topic_match_popularity": round(float(np.mean(cold_topic_prec_pop)) if cold_topic_prec_pop else 0.0, 4),
            "cold_start_topic_match_hybrid": round(float(np.mean(cold_topic_prec_ours)) if cold_topic_prec_ours else 0.0, 4),
            "fpgrowth_rules_mined": rules_qs.count(),
            "fpgrowth_avg_lift": round(float(np.mean(list(rules_qs.values_list("lift", flat=True)))) if rules_qs.exists() else 0.0, 3),
            "fpgrowth_avg_confidence": round(float(np.mean(list(rules_qs.values_list("confidence", flat=True)))) if rules_qs.exists() else 0.0, 3),
        }

        # ==========================================================
        # 4. F7 TRENDS, SPIKE DETECTION, CMS & SPAM ANOMALY DETECTION
        # ==========================================================
        self.stdout.write(self.style.NOTICE("Evaluating F7 Spike Detection, Count-Min Sketch & Spam Anomaly Detection..."))
        truth_spike_ids = {s["topic_id"] for s in gt.get("planted_topic_spikes", [])}
        truth_spam_ids = {s["user_id"] for s in gt.get("planted_spam_accounts", [])}

        # Run spam anomaly detection first so spike detection can compare raw vs spam-filtered stream
        rule_anom = run_anomaly_detection(mode="rule", persist=False)
        hybrid_anom = run_anomaly_detection(mode="hybrid", persist=True)

        run_trend_and_spike_detection(window_days=14, exclude_flagged_spam=False)
        raw_spike_ids = set(
            TopicTrendSnapshot.objects.filter(window_days=14, is_spike=True).values_list("topic_id", flat=True)
        )

        trend_summary = run_trend_and_spike_detection(window_days=14, exclude_flagged_spam=True)
        clean_spike_ids = set(
            TopicTrendSnapshot.objects.filter(window_days=14, is_spike=True).values_list("topic_id", flat=True)
        )

        results["f7_monitoring"] = {
            "Spike Detector: Raw Stream (Baseline)": _prf1(raw_spike_ids, truth_spike_ids),
            "Spike Detector: Spam-Filtered Sliding Window (Ours)": _prf1(clean_spike_ids, truth_spike_ids),
            "Spam Detector: Rule Baseline": _prf1(set(rule_anom["flagged_user_ids"]), truth_spam_ids),
            "Spam Detector: Isolation Forest + Behavioral (Ours)": _prf1(set(hybrid_anom["flagged_user_ids"]), truth_spam_ids),
            "count_min_sketch_avg_rel_error": trend_summary["avg_cms_rel_error"],
        }

        # ==========================================================
        # 5. F8 RESEARCH ASSISTANT (RAG) EVALUATION
        # ==========================================================
        self.stdout.write(self.style.NOTICE("Evaluating F8 Research Assistant (RAG Retrieval Recall, MRR & Citation Grounding)..."))
        rag_recalls, rag_mrrs, grounding_rates, latencies = [], [], [], []
        backend_used = "extractive_mmr_rag"

        for b in benchmarks:
            rel_set = set(b["relevant_paper_ids"])
            out = answer_research_question(b["question"], user=None, top_k=5, save_log=False)
            backend_used = out["backend"]
            latencies.append(out["latency_ms"])

            retrieved_paper_ids = [p["paper_id"] for p in out["passages"] if p.get("paper_id")]
            # Also map library_resource_id back to ExternalPaper.id if chunk came from library
            for p in out["passages"]:
                if not p.get("paper_id") and p.get("resource_id"):
                    ep_id = ExternalPaper.objects.filter(library_resource_id=p["resource_id"]).values_list("id", flat=True).first()
                    if ep_id:
                        retrieved_paper_ids.append(ep_id)

            rag_recalls.append(1.0 if any(pid in rel_set for pid in retrieved_paper_ids[:5]) else 0.0)
            rag_mrrs.append(_mrr(retrieved_paper_ids, rel_set))

            # Citation grounding rate: fraction of answer bullet/claim lines containing [k] citation
            claim_lines = [ln.strip() for ln in out["answer"].splitlines() if ln.strip().startswith("-")]
            if claim_lines:
                cited = sum(1 for ln in claim_lines if re.search(r"\[\d+\]", ln))
                grounding_rates.append(cited / len(claim_lines))
            else:
                grounding_rates.append(1.0 if re.search(r"\[\d+\]", out["answer"]) else 0.0)

        results["f8_rag"] = {
            "questions_evaluated": len(benchmarks),
            "backend_used": backend_used,
            "retrieval_recall_at_5": round(float(np.mean(rag_recalls)) if rag_recalls else 0.0, 4),
            "retrieval_mrr": round(float(np.mean(rag_mrrs)) if rag_mrrs else 0.0, 4),
            "citation_grounding_rate": round(float(np.mean(grounding_rates)) if grounding_rates else 0.0, 4),
            "avg_latency_ms": int(np.mean(latencies)) if latencies else 0,
        }

        # Persist results.json and REPORT_TABLES.md
        results_path = eval_dir / "results.json"
        results_path.write_text(json.dumps(results, indent=2), encoding="utf-8")

        md_lines = [
            "# Chanakya Research Commons — Quantitative Evaluation Results\n",
            "Reproduce with: `python manage.py run_evaluations`\n",
            "## 1. F5 Unified Search (Keyword vs. Semantic vs. Hybrid + PageRank)\n",
            "| Method | Queries | P@5 | P@10 | R@10 | MRR | NDCG@10 |",
            "|---|---:|---:|---:|---:|---:|---:|",
        ]
        for name, m in results["f5_search"].items():
            md_lines.append(
                f"| {name} | {m['queries_tested']} | {m['precision_at_5']:.4f} | {m['precision_at_10']:.4f} | "
                f"{m['recall_at_10']:.4f} | {m['mrr']:.4f} | {m['ndcg_at_10']:.4f} |"
            )

        md_lines += [
            "\n## 2. F5 Near-Duplicate Detection & Entity Resolution (80 Planted Pairs)\n",
            "| Method | TP | FP | FN | Precision | Recall | F1 |",
            "|---|---:|---:|---:|---:|---:|---:|",
        ]
        for name, m in results["f5_deduplication"].items():
            md_lines.append(
                f"| {name} | {m['tp']} | {m['fp']} | {m['fn']} | {m['precision']:.4f} | {m['recall']:.4f} | {m['f1']:.4f} |"
            )

        md_lines += [
            "\n## 3. F6 Paper Recommendations (Chronological 80/20 Holdout Split)\n",
            "| Method | Users | P@5 | R@10 | HitRate@10 | NDCG@10 |",
            "|---|---:|---:|---:|---:|---:|",
        ]
        for name, m in results["f6_recommendations"].items():
            md_lines.append(
                f"| {name} | {m['users_evaluated']} | {m['precision_at_5']:.4f} | {m['recall_at_10']:.4f} | "
                f"{m['hit_rate_at_10']:.4f} | {m['ndcg_at_10']:.4f} |"
            )

        cs = results["f6_cold_start_and_fpgrowth"]
        md_lines += [
            f"\n- **Cold-Start Topic Match@5** ({cs['cold_start_users']} zero-history users): Popularity Baseline = `{cs['cold_start_topic_match_popularity']}` vs. Hybrid Profile-Aware = `{cs['cold_start_topic_match_hybrid']}`",
            f"- **FP-Growth Association Rules**: `{cs['fpgrowth_rules_mined']}` rules mined (avg lift = `{cs['fpgrowth_avg_lift']}`, avg confidence = `{cs['fpgrowth_avg_confidence']}`)",
        ]

        md_lines += [
            "\n## 4. F7 Trends, Spike Alerts & Spam Anomaly Detection\n",
            "| Detector | TP | FP | FN | Precision | Recall | F1 |",
            "|---|---:|---:|---:|---:|---:|---:|",
        ]
        for name, m in results["f7_monitoring"].items():
            if isinstance(m, dict):
                md_lines.append(
                    f"| {name} | {m['tp']} | {m['fp']} | {m['fn']} | {m['precision']:.4f} | {m['recall']:.4f} | {m['f1']:.4f} |"
                )
        md_lines.append(
            f"\n- **Count-Min Sketch (w=256, d=4) Mean Relative Error**: `{results['f7_monitoring']['count_min_sketch_avg_rel_error']}`"
        )

        rag = results["f8_rag"]
        md_lines += [
            "\n## 5. F8 Research Assistant (RAG)\n",
            f"- **Backend**: `{rag['backend_used']}` ({rag['questions_evaluated']} domain research questions)",
            f"- **Retrieval Hit@5 (Recall@5)**: `{rag['retrieval_recall_at_5']}`",
            f"- **Retrieval MRR**: `{rag['retrieval_mrr']}`",
            f"- **Citation Grounding Rate**: `{rag['citation_grounding_rate']}`",
            f"- **Average End-to-End Latency**: `{rag['avg_latency_ms']} ms`",
        ]

        report_md = eval_dir / "REPORT_TABLES.md"
        report_md.write_text("\n".join(md_lines) + "\n", encoding="utf-8")

        self.stdout.write(self.style.SUCCESS(f"Evaluations complete! Saved to {results_path} and {report_md}"))
        self.stdout.write(json.dumps(results, indent=2))
