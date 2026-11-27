import json
import logging
import re
import time

import numpy as np
import requests
from django.conf import settings
from django.db.models import FloatField
from pgvector.django import CosineDistance

from papers.models import ExternalPaper
from research_library.models import ResearchIngestion, ResearchResource
from research_library.object_storage import get_minio_client
from trends.models import ActivityEvent
from unified_search.embedding_service import generate_embedding, get_embedding_model

from .models import AssistantQueryLog, DocumentChunk

logger = logging.getLogger(__name__)


def _split_into_chunks(text, max_chars=900, overlap=120):
    clean = " ".join((text or "").split())
    if not clean:
        return []
    if len(clean) <= max_chars:
        return [clean]
    chunks = []
    start = 0
    while start < len(clean):
        end = min(len(clean), start + max_chars)
        if end < len(clean):
            last_period = clean.rfind(". ", start + max_chars // 2, end)
            if last_period != -1:
                end = last_period + 1
        piece = clean[start:end].strip()
        if piece:
            chunks.append(piece)
        if end >= len(clean):
            break
        start = max(end - overlap, start + 1)
    return chunks


def _fetch_processed_pdf_text(resource):
    """Attempt to read extracted page text from MinIO processed/{checksum}.json if ingested."""
    ing = ResearchIngestion.objects.filter(resource=resource, status="completed").first()
    if not ing or not ing.checksum_sha256:
        return ""
    try:
        client = get_minio_client()
        obj = client.get_object(ing.bucket_name, f"processed/{ing.checksum_sha256}.json")
        try:
            payload = json.loads(obj.read().decode("utf-8"))
        finally:
            obj.close()
            obj.release_conn()
        pages = payload.get("extracted_pages") or []
        return "\n".join(p.get("text", "") for p in pages[:12] if p.get("text"))
    except Exception:
        return ""


def build_rag_chunks(batch_size=64):
    """
    Indexes passage-level DocumentChunks for all Chanakya Library resources (including
    MinIO extracted PDF text when available) and ExternalPaper abstracts, generating
    384-dim pgvector embeddings in fast batches.
    """
    existing_res_ids = set(
        DocumentChunk.objects.filter(resource__isnull=False).values_list("resource_id", flat=True)
    )
    existing_paper_ids = set(
        DocumentChunk.objects.filter(external_paper__isnull=False).values_list("external_paper_id", flat=True)
    )

    pending_chunks = []

    # 1. Library resources
    for res in ResearchResource.objects.exclude(id__in=existing_res_ids).iterator(chunk_size=200):
        pdf_text = _fetch_processed_pdf_text(res) if res.resource_type == "paper" else ""
        full_text = f"{res.title}. {res.description or ''} {pdf_text}".strip()
        pieces = _split_into_chunks(full_text, max_chars=900, overlap=120)[:6]
        label = f"Chanakya Library | {res.title[:70]}"
        for idx, piece in enumerate(pieces):
            pending_chunks.append(
                DocumentChunk(
                    source_kind="library_resource",
                    resource=res,
                    chunk_index=idx,
                    title=res.title[:500],
                    text=piece,
                    citation_label=label[:255],
                    source_url=f"/library/resource/{res.id}/",
                )
            )

    # 2. External papers (skip those already indexed via linked library resource to avoid dup passages)
    for paper in ExternalPaper.objects.exclude(id__in=existing_paper_ids).iterator(chunk_size=300):
        if not paper.abstract or len(paper.abstract) < 40:
            continue
        authors_short = ", ".join((paper.authors or [])[:3])
        year_part = f" ({paper.publication_year})" if paper.publication_year else ""
        sources_part = ", ".join(paper.sources or [paper.get_primary_source_display()])
        label = f"{authors_short or sources_part}{year_part} — {paper.title[:60]}"
        full_text = f"{paper.title}. {paper.abstract}"
        pieces = _split_into_chunks(full_text, max_chars=900, overlap=100)[:3]
        for idx, piece in enumerate(pieces):
            pending_chunks.append(
                DocumentChunk(
                    source_kind="external_paper",
                    external_paper=paper,
                    chunk_index=idx,
                    title=paper.title[:500],
                    text=piece,
                    citation_label=label[:255],
                    source_url=f"/papers/{paper.id}/",
                )
            )

    if not pending_chunks:
        return {"chunks_created": 0, "total_chunks": DocumentChunk.objects.count()}

    model = get_embedding_model()
    texts = [c.text for c in pending_chunks]
    vecs = model.encode(texts, batch_size=batch_size, normalize_embeddings=True, show_progress_bar=False)
    for chunk, vec in zip(pending_chunks, vecs):
        chunk.embedding = vec.tolist()

    DocumentChunk.objects.bulk_create(pending_chunks, batch_size=200)
    return {"chunks_created": len(pending_chunks), "total_chunks": DocumentChunk.objects.count()}


def retrieve_passages(question, top_k=6):
    """
    Hybrid dense + lexical reranked passage retrieval over DocumentChunk (pgvector).
    Ensures document diversity (at most 1 passage per paper/resource).
    """
    if not DocumentChunk.objects.exists():
        build_rag_chunks()

    q_vec = generate_embedding(question)
    candidates = list(
        DocumentChunk.objects.filter(embedding__isnull=False)
        .select_related("resource", "external_paper")
        .annotate(distance=CosineDistance("embedding", q_vec))
        .order_by("distance")[: top_k * 4]
    )

    q_tokens = {w for w in re.findall(r"[a-z0-9]{3,}", question.lower())}
    reranked = []
    for c in candidates:
        sem_sim = max(0.0, 1.0 - float(c.distance) / 2.0)
        doc_tokens = set(re.findall(r"[a-z0-9]{3,}", f"{c.title} {c.text}".lower()))
        lex_overlap = (len(q_tokens & doc_tokens) / len(q_tokens)) if q_tokens else 0.0
        # Slight boost for Chanakya Library resources saved by university members
        lib_bonus = 0.03 if c.source_kind == "library_resource" else 0.0
        score = round(0.75 * sem_sim + 0.25 * lex_overlap + lib_bonus, 4)
        reranked.append((score, sem_sim, c))

    reranked.sort(key=lambda x: -x[0])

    # Deduplicate by underlying title/paper so citations come from diverse sources
    selected = []
    seen_titles = set()
    for score, sem_sim, c in reranked:
        norm_key = re.sub(r"[^a-z0-9]+", "", c.title.lower())[:60]
        if norm_key in seen_titles:
            continue
        seen_titles.add(norm_key)
        selected.append(
            {
                "rank": len(selected) + 1,
                "chunk_id": c.id,
                "title": c.title,
                "text": c.text,
                "citation_label": c.citation_label or c.title[:80],
                "source_kind": c.get_source_kind_display(),
                "source_url": c.source_url,
                "score": score,
                "semantic_similarity": round(sem_sim, 4),
                "paper_id": c.external_paper_id,
                "resource_id": c.resource_id,
                "sources": (c.external_paper.sources if c.external_paper else ["Chanakya Library"]),
                "year": (c.external_paper.publication_year if c.external_paper else None),
            }
        )
        if len(selected) >= top_k:
            break

    return selected


def _try_ollama_answer(question, passages):
    """
    Auto-detect local Ollama server and generate a citation-grounded answer if running.
    Returns (answer_text, model_name) or (None, None) if Ollama is unavailable.
    """
    ollama_url = getattr(settings, "OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
    preferred_model = getattr(settings, "OLLAMA_MODEL", "llama3.2:3b")
    timeout = getattr(settings, "OLLAMA_TIMEOUT", 15)

    try:
        tags_resp = requests.get(f"{ollama_url}/api/tags", timeout=1.5)
        if tags_resp.status_code != 200:
            return None, None
        models = [m.get("name") for m in (tags_resp.json().get("models") or []) if m.get("name")]
        if not models:
            return None, None
        chosen_model = preferred_model if preferred_model in models else models[0]
    except Exception:
        return None, None

    context_blocks = []
    for p in passages[:5]:
        context_blocks.append(f"[{p['rank']}] {p['title']} ({p['source_kind']}):\n{p['text'][:550]}")
    context_str = "\n\n".join(context_blocks)

    prompt = (
        "You are Sutra, the Chanakya University Research Assistant. Answer the researcher's question "
        "in 3-5 concise sentences ONLY using the retrieved scholarly passages below. Cite every factual "
        "claim inline using square brackets like [1], [2]. Never invent papers or facts outside the passages.\n\n"
        f"Question: {question}\n\n"
        f"Retrieved Passages:\n{context_str}\n\n"
        "Grounded Answer:"
    )

    try:
        gen_resp = requests.post(
            f"{ollama_url}/api/generate",
            json={
                "model": chosen_model,
                "prompt": prompt,
                "stream": False,
                "options": {"temperature": 0.2, "num_predict": 260},
            },
            timeout=timeout,
        )
        if gen_resp.status_code == 200:
            text = (gen_resp.json().get("response") or "").strip()
            if text:
                return text, f"ollama:{chosen_model}"
    except Exception as exc:
        logger.warning("Ollama generation fell back to extractive RAG: %s", exc)

    return None, None


def _extractive_rag_synthesize(question, passages):
    """
    Zero-dependency offline grounded RAG synthesizer:
      - Splits retrieved passages into sentences.
      - Encodes candidate sentences with all-MiniLM-L6-v2 and selects top diverse sentences
        via Maximal Marginal Relevance (MMR) against the question embedding.
      - Composes a structured scholarly synthesis where every sentence has an explicit [k] citation.
    """
    if not passages:
        return (
            "No sufficiently relevant passages were found in the Chanakya Library or ingested scholarly "
            "corpus for this question. Try broadening your query or ingesting additional papers."
        )

    sentence_candidates = []
    for p in passages:
        # Remove leading duplicate title prefix if present
        body = p["text"]
        if body.lower().startswith(p["title"].lower()):
            body = body[len(p["title"]):].lstrip(". :-")
        sents = re.split(r"(?<=[.!?])\s+", body)
        for s in sents:
            clean = s.strip()
            if 40 <= len(clean) <= 420:
                sentence_candidates.append((p["rank"], clean))

    if not sentence_candidates:
        bullets = [f"- {p['title']} [{p['rank']}]: {p['text'][:220]}... [{p['rank']}]" for p in passages[:3]]
        return "Based on the retrieved literature:\n\n" + "\n".join(bullets)

    model = get_embedding_model()
    q_vec = np.array(generate_embedding(question), dtype=np.float32)
    sent_texts = [s for _, s in sentence_candidates]
    sent_vecs = model.encode(sent_texts, batch_size=32, normalize_embeddings=True, show_progress_bar=False)
    q_sims = sent_vecs @ q_vec

    # Maximal Marginal Relevance (MMR) to pick 4-5 informative, non-redundant sentences
    selected_indices = []
    used_ranks = []
    lam = 0.72
    target_count = min(5, len(sentence_candidates))

    for _ in range(target_count):
        best_idx = None
        best_mmr = -1e9
        for idx in range(len(sentence_candidates)):
            if idx in selected_indices:
                continue
            rel = float(q_sims[idx])
            redundancy = (
                max(float(np.dot(sent_vecs[idx], sent_vecs[s_i])) for s_i in selected_indices)
                if selected_indices
                else 0.0
            )
            # Encourage multi-source coverage across passages
            rank_pen = 0.08 if sentence_candidates[idx][0] in used_ranks else 0.0
            mmr = lam * rel - (1.0 - lam) * redundancy - rank_pen
            if mmr > best_mmr:
                best_mmr = mmr
                best_idx = idx
        if best_idx is None:
            break
        selected_indices.append(best_idx)
        used_ranks.append(sentence_candidates[best_idx][0])

    # Build grounded synthesis
    cited_ranks = sorted(set(sentence_candidates[i][0] for i in selected_indices))
    rank_badges = ", ".join(f"[{r}]" for r in cited_ranks)

    lines = [
        f"Based on {len(passages)} retrieved sources from the Chanakya Library and external scholarly corpus ({rank_badges}), key findings addressing your question are:\n"
    ]
    for idx in selected_indices:
        rank, sent = sentence_candidates[idx]
        if not sent.endswith((".", "!", "?")):
            sent += "."
        lines.append(f"- {sent} [{rank}]")

    return "\n".join(lines)


def answer_research_question(question, user=None, top_k=6, save_log=True):
    """
    End-to-end F8 RAG pipeline:
      1. Hybrid passage retrieval (pgvector + lexical reranking)
      2. Grounded answer generation (Ollama if available -> Extractive MMR RAG fallback)
      3. Persist audit log + activity event
    """
    t0 = time.perf_counter()
    passages = retrieve_passages(question, top_k=top_k)

    ollama_ans, ollama_backend = _try_ollama_answer(question, passages)
    if ollama_ans:
        answer = ollama_ans
        backend = ollama_backend
    else:
        answer = _extractive_rag_synthesize(question, passages)
        backend = "extractive_mmr_rag"

    latency_ms = int((time.perf_counter() - t0) * 1000)

    if save_log and user and getattr(user, "is_authenticated", False):
        AssistantQueryLog.objects.create(
            user=user,
            question=question,
            answer=answer,
            citations=passages,
            backend_used=backend,
            latency_ms=latency_ms,
        )
        ActivityEvent.objects.create(
            user=user,
            event_type="assistant_query",
            query_text=question[:255],
            metadata={"backend": backend, "passages_count": len(passages)},
        )

    return {
        "question": question,
        "answer": answer,
        "passages": passages,
        "backend": backend,
        "latency_ms": latency_ms,
    }
