import math

import networkx as nx

from .models import ExternalPaper, PaperCitation


def resolve_citations_and_compute_pagerank(damping=0.85):
    """
    1. Resolves PaperCitation.cited_external_id -> ExternalPaper where present in corpus.
    2. Builds a directed citation graph using NetworkX and computes PageRank.
    3. Combines citation-graph PageRank with log-normalized global citation counts
       so scores lie cleanly in [0.0, 1.0] for hybrid ranking in F5 Unified Search.
    """
    openalex_to_id = {
        oa_id: pk
        for pk, oa_id in ExternalPaper.objects.exclude(openalex_id="").values_list("id", "openalex_id")
    }
    doi_to_id = {
        doi.lower(): pk
        for pk, doi in ExternalPaper.objects.exclude(doi="").values_list("id", "doi")
    }

    # Resolve unresolved citation edges into internal corpus links
    unresolved = PaperCitation.objects.filter(cited_paper__isnull=True).exclude(cited_external_id="")
    to_update = []
    for edge in unresolved.iterator(chunk_size=1000):
        target_id = openalex_to_id.get(edge.cited_external_id) or doi_to_id.get(edge.cited_external_id.lower())
        if target_id and target_id != edge.citing_paper_id:
            edge.cited_paper_id = target_id
            to_update.append(edge)
            if len(to_update) >= 500:
                PaperCitation.objects.bulk_update(to_update, ["cited_paper"])
                to_update = []
    if to_update:
        PaperCitation.objects.bulk_update(to_update, ["cited_paper"])

    # Build directed citation graph (citing -> cited)
    G = nx.DiGraph()
    papers = list(ExternalPaper.objects.values("id", "citation_count", "openalex_id"))
    if not papers:
        return {"nodes": 0, "edges": 0, "internal_edges": 0}

    paper_ids = set()
    max_log_cite = 1.0
    cite_counts = {}
    for p in papers:
        node_key = f"p:{p['id']}"
        G.add_node(node_key)
        paper_ids.add(p["id"])
        cite_counts[p["id"]] = p["citation_count"] or 0
        max_log_cite = max(max_log_cite, math.log1p(p["citation_count"] or 0))

    internal_edges = 0
    total_edges = 0
    for citing_id, cited_id, cited_ext in PaperCitation.objects.values_list(
        "citing_paper_id", "cited_paper_id", "cited_external_id"
    ).iterator(chunk_size=2000):
        src = f"p:{citing_id}"
        if cited_id:
            dst = f"p:{cited_id}"
            G.add_edge(src, dst)
            internal_edges += 1
            total_edges += 1
        elif cited_ext:
            dst = f"ext:{cited_ext}"
            G.add_edge(src, dst)
            total_edges += 1

    # Compute PageRank over the citation graph
    pr_raw = nx.pagerank(G, alpha=damping, max_iter=100) if G.number_of_edges() > 0 else {}
    paper_pr = {pid: pr_raw.get(f"p:{pid}", 0.0) for pid in paper_ids}

    min_pr = min(paper_pr.values()) if paper_pr else 0.0
    max_pr = max(paper_pr.values()) if paper_pr else 1.0
    pr_span = (max_pr - min_pr) if max_pr > min_pr else 1.0

    # Persist normalized PageRank blended with log global citation authority
    objs = []
    for pid in paper_ids:
        norm_pr = (paper_pr[pid] - min_pr) / pr_span if max_pr > min_pr else 0.0
        norm_global = math.log1p(cite_counts[pid]) / max_log_cite
        combined = round(0.60 * norm_pr + 0.40 * norm_global, 6)
        objs.append(ExternalPaper(id=pid, pagerank_score=combined))

    ExternalPaper.objects.bulk_update(objs, ["pagerank_score"], batch_size=500)

    return {
        "nodes": G.number_of_nodes(),
        "corpus_papers": len(paper_ids),
        "edges": total_edges,
        "internal_edges": internal_edges,
    }
