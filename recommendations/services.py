import logging
from collections import Counter, defaultdict

import networkx as nx
import numpy as np
import pandas as pd
from django.contrib.auth import get_user_model
from django.db.models import Count, Q
from mlxtend.frequent_patterns import association_rules, fpgrowth
from mlxtend.preprocessing import TransactionEncoder

from accounts.models import MemberFollow, Profile, TopicFollow
from discussions.models import Comment, DiscussionPost
from research_library.models import ResearchResource, SavedResearchItem
from unified_search.embedding_service import generate_embedding
from unified_search.models import ProfileEmbedding, ResearchEmbedding

from .models import AssociationRule, MemberCommunity

logger = logging.getLogger(__name__)
User = get_user_model()


# ==========================================
# 1. POPULAR / COLD-START FALLBACK RESOURCES
# ==========================================

def get_popular_resources(limit=10, exclude_ids=None, department_id=None):
    exclude_ids = set(exclude_ids or [])
    qs = ResearchResource.objects.exclude(id__in=exclude_ids).select_related("uploaded_by")

    if department_id:
        dept_qs = (
            qs.filter(saves__user__profile__department_id=department_id)
            .annotate(save_count=Count("saves", distinct=True))
            .order_by("-save_count", "-created_at")[:limit]
        )
        dept_list = list(dept_qs)
        if len(dept_list) >= limit:
            for item in dept_list:
                item.rec_reason = "Popular in your department"
            return dept_list
        exclude_ids.update(r.id for r in dept_list)
        remaining = list(
            ResearchResource.objects.exclude(id__in=exclude_ids)
            .select_related("uploaded_by")
            .annotate(save_count=Count("saves", distinct=True))
            .order_by("-save_count", "-created_at")[: limit - len(dept_list)]
        )
        for item in dept_list:
            item.rec_reason = "Popular in your department"
        for item in remaining:
            item.rec_reason = "Most saved across Chanakya"
        return dept_list + remaining

    items = list(
        qs.annotate(save_count=Count("saves", distinct=True)).order_by("-save_count", "-created_at")[:limit]
    )
    for item in items:
        item.rec_reason = "Most saved across Chanakya"
    return items


# ==========================================
# 2. HYBRID PAPER RECOMMENDATIONS
#    (Content Embeddings + Collaborative Filtering + Cold-Start)
# ==========================================

def _build_user_interest_vector(user, profile, saved_ids):
    """
    Build a normalized 384-dim user preference vector from:
      - Mean embedding of the user's saved papers (if any)
      - Semantic embedding of profile research interests & followed/selected topics
    """
    vectors = []
    weights = []

    if saved_ids:
        saved_embs = list(
            ResearchEmbedding.objects.filter(resource_id__in=saved_ids).values_list("embedding", flat=True)
        )
        if saved_embs:
            arr = np.array(saved_embs, dtype=np.float32)
            mean_saved = arr.mean(axis=0)
            norm = np.linalg.norm(mean_saved)
            if norm > 0:
                vectors.append(mean_saved / norm)
                weights.append(0.65)

    if profile:
        prof_emb = ProfileEmbedding.objects.filter(profile=profile).values_list("embedding", flat=True).first()
        if prof_emb is not None:
            v = np.array(prof_emb, dtype=np.float32)
            norm = np.linalg.norm(v)
            if norm > 0:
                vectors.append(v / norm)
                weights.append(0.35 if vectors else 1.0)
        else:
            topic_names = list(profile.topics.values_list("name", flat=True))
            followed_topics = list(
                TopicFollow.objects.filter(user=user).select_related("topic").values_list("topic__name", flat=True)
            )
            text = " ".join(
                filter(None, [profile.research_interests, " ".join(set(topic_names + followed_topics))])
            ).strip()
            if text:
                try:
                    v = np.array(generate_embedding(text), dtype=np.float32)
                    vectors.append(v)
                    weights.append(0.35 if vectors else 1.0)
                except Exception:
                    pass

    if not vectors:
        return None

    combined = sum(w * v for w, v in zip(weights, vectors))
    norm = np.linalg.norm(combined)
    return (combined / norm) if norm > 0 else None


def _collaborative_scores(user_id, saved_ids, all_saves_by_user=None):
    """
    User-based collaborative filtering cosine similarity over save baskets.
    Returns dict {candidate_resource_id: normalized_cf_score in [0, 1]}.
    """
    if not saved_ids:
        return {}

    if all_saves_by_user is None:
        all_saves_by_user = defaultdict(set)
        for uid, rid in SavedResearchItem.objects.values_list("user_id", "resource_id").iterator(chunk_size=2000):
            all_saves_by_user[uid].add(rid)

    target_set = set(saved_ids)
    target_norm = np.sqrt(len(target_set))
    if target_norm == 0:
        return {}

    raw_scores = defaultdict(float)
    for other_uid, other_set in all_saves_by_user.items():
        if other_uid == user_id or not other_set:
            continue
        overlap = len(target_set & other_set)
        if overlap == 0:
            continue
        sim = overlap / (target_norm * np.sqrt(len(other_set)))
        for cand_rid in other_set - target_set:
            raw_scores[cand_rid] += sim

    if not raw_scores:
        return {}
    max_val = max(raw_scores.values())
    return {rid: (val / max_val) for rid, val in raw_scores.items()} if max_val > 0 else {}


def _fpgrowth_boost_scores(saved_ids):
    """
    Boost candidate resources triggered by FP-Growth association rules from the user's saved items.
    """
    if not saved_ids:
        return {}
    rules = AssociationRule.objects.filter(antecedent_id__in=saved_ids).exclude(consequent_id__in=saved_ids)
    raw = defaultdict(float)
    for r in rules:
        raw[r.consequent_id] = max(raw[r.consequent_id], min(1.0, r.confidence * min(r.lift, 5.0) / 3.0))
    return dict(raw)


def get_paper_recommendations(user, limit=10, mode="hybrid", override_saved_ids=None, all_saves_by_user=None):
    """
    Recommends Chanakya Library papers for `user`.
    Modes (used both in production and in quantitative evaluation):
      - 'popularity': popularity baseline
      - 'content': content-based cosine similarity on 384-dim embeddings
      - 'cf': collaborative filtering over user save baskets
      - 'hybrid': 0.50 content + 0.30 CF + 0.12 FP-Growth + 0.08 popularity (with cold-start fallback)
    """
    if override_saved_ids is not None:
        saved_ids = set(override_saved_ids)
    else:
        saved_ids = set(
            SavedResearchItem.objects.filter(user=user).values_list("resource_id", flat=True)
        )

    profile = Profile.objects.filter(user=user).select_related("department").prefetch_related("topics").first()
    dept_id = profile.department_id if profile else None

    if mode == "popularity":
        return get_popular_resources(limit=limit, exclude_ids=saved_ids, department_id=None)

    # Candidate pool with embeddings & popularity
    candidates = list(
        ResearchResource.objects.exclude(id__in=saved_ids)
        .select_related("uploaded_by")
        .annotate(save_count=Count("saves", distinct=True))
    )
    if not candidates:
        return []

    max_saves = max((c.save_count for c in candidates), default=1) or 1
    pop_scores = {c.id: np.log1p(c.save_count) / np.log1p(max_saves) for c in candidates}

    # Content-based embedding similarity
    content_scores = {}
    user_vec = _build_user_interest_vector(user, profile, saved_ids)
    if user_vec is not None:
        emb_rows = list(
            ResearchEmbedding.objects.filter(resource_id__in=[c.id for c in candidates]).values_list(
                "resource_id", "embedding"
            )
        )
        if emb_rows:
            rids = [r[0] for r in emb_rows]
            mat = np.array([r[1] for r in emb_rows], dtype=np.float32)
            sims = mat @ user_vec
            for rid, s in zip(rids, sims):
                content_scores[rid] = float(max(0.0, (s + 1.0) / 2.0))

    # Collaborative filtering & FP-Growth
    cf_scores = _collaborative_scores(user.id, saved_ids, all_saves_by_user=all_saves_by_user) if saved_ids else {}
    fp_scores = _fpgrowth_boost_scores(saved_ids) if saved_ids else {}

    # Pure Cold-Start: no saves AND no profile vector
    if not saved_ids and user_vec is None:
        return get_popular_resources(limit=limit, exclude_ids=saved_ids, department_id=dept_id)

    scored = []
    for res in candidates:
        c_score = content_scores.get(res.id, 0.0)
        cf_score = cf_scores.get(res.id, 0.0)
        fp_score = fp_scores.get(res.id, 0.0)
        p_score = pop_scores.get(res.id, 0.0)

        if mode == "content":
            final = c_score
            reason = "Matches your research interests"
        elif mode == "cf":
            final = cf_score if cf_scores else p_score
            reason = "Saved by similar researchers"
        else:
            if saved_ids:
                final = 0.45 * c_score + 0.30 * cf_score + 0.15 * fp_score + 0.10 * p_score
                if fp_score >= 0.25:
                    reason = "Frequently co-saved with your library (FP-Growth)"
                elif cf_score >= 0.25:
                    reason = "Researchers with similar libraries saved this"
                else:
                    reason = "Semantically aligned with your reading & interests"
            else:
                # Cold-start with profile interests/department
                final = 0.70 * c_score + 0.30 * p_score
                reason = "Recommended for your department & profile interests"

        res.rec_score = round(float(final), 4)
        res.rec_reason = reason
        scored.append((final, res))

    scored.sort(key=lambda pair: (-pair[0], -pair[1].save_count, -pair[1].id))
    return [res for _, res in scored[:limit]]


# ==========================================
# 3. FP-GROWTH ASSOCIATION RULE MINING
#    ("Members who saved this also saved")
# ==========================================

def compute_association_rules(min_support=0.04, min_confidence=0.20, min_lift=1.05):
    """
    Runs mlxtend FP-Growth over member save baskets (SavedResearchItem) and stores
    pairwise association rules (antecedent -> consequent) with support, confidence, lift.
    """
    baskets_map = defaultdict(set)
    for uid, rid in SavedResearchItem.objects.values_list("user_id", "resource_id").iterator(chunk_size=2000):
        baskets_map[uid].add(rid)

    transactions = [sorted(list(items)) for items in baskets_map.values() if len(items) >= 2]
    if len(transactions) < 3:
        return {"transactions": len(transactions), "rules_count": 0}

    # Adaptive min_support for small vs large user bases
    eff_support = max(min_support, 2.0 / len(transactions))

    te = TransactionEncoder()
    te_ary = te.fit(transactions).transform(transactions)
    df = pd.DataFrame(te_ary, columns=te.columns_)

    freq_itemsets = fpgrowth(df, min_support=eff_support, use_colnames=True, max_len=2)
    if freq_itemsets.empty:
        return {"transactions": len(transactions), "rules_count": 0}

    # Pairwise co-save counts
    co_counts = Counter()
    for items in transactions:
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                co_counts[(items[i], items[j])] += 1
                co_counts[(items[j], items[i])] += 1

    rules_df = association_rules(freq_itemsets, metric="confidence", min_threshold=min_confidence)
    if rules_df.empty:
        return {"transactions": len(transactions), "rules_count": 0}

    rules_df = rules_df[rules_df["lift"] >= min_lift]

    AssociationRule.objects.all().delete()
    to_create = []
    seen_pairs = set()
    for row in rules_df.itertuples(index=False):
        ants = list(row.antecedents)
        cons = list(row.consequents)
        if len(ants) != 1 or len(cons) != 1:
            continue
        a_id, c_id = int(ants[0]), int(cons[0])
        if a_id == c_id or (a_id, c_id) in seen_pairs:
            continue
        seen_pairs.add((a_id, c_id))
        to_create.append(
            AssociationRule(
                antecedent_id=a_id,
                consequent_id=c_id,
                support=round(float(row.support), 4),
                confidence=round(float(row.confidence), 4),
                lift=round(float(row.lift), 4),
                co_save_count=co_counts.get((a_id, c_id), 0),
            )
        )

    if to_create:
        AssociationRule.objects.bulk_create(to_create, batch_size=500, ignore_conflicts=True)

    return {
        "transactions": len(transactions),
        "frequent_itemsets": int(len(freq_itemsets)),
        "rules_count": len(to_create),
    }


def get_also_saved_resources(resource, user=None, limit=6):
    """
    Returns 'Members who saved this also saved' for a library item:
      1. First uses mined FP-Growth AssociationRule rows (with lift & confidence).
      2. Augments with direct co-save counts if fewer than `limit` rules exist.
      3. Falls back to semantic vector neighbors for newly added zero-co-save items.
    """
    exclude_ids = {resource.id}
    if user and getattr(user, "is_authenticated", False):
        exclude_ids.update(
            SavedResearchItem.objects.filter(user=user).values_list("resource_id", flat=True)
        )

    results = []
    seen = set(exclude_ids)

    # 1. FP-Growth association rules
    rules = (
        AssociationRule.objects.filter(antecedent=resource)
        .exclude(consequent_id__in=seen)
        .select_related("consequent", "consequent__uploaded_by")
        .order_by("-lift", "-confidence", "-co_save_count")[:limit]
    )
    for rule in rules:
        item = rule.consequent
        item.co_save_count = rule.co_save_count
        item.rule_confidence = round(rule.confidence * 100, 1)
        item.rule_lift = round(rule.lift, 2)
        item.also_saved_method = "FP-Growth Rule"
        results.append(item)
        seen.add(item.id)

    # 2. Direct co-saves fallback
    if len(results) < limit:
        members_who_saved = SavedResearchItem.objects.filter(resource=resource).values("user_id")
        co_saved = (
            ResearchResource.objects.filter(saves__user_id__in=members_who_saved)
            .exclude(id__in=seen)
            .annotate(
                co_save_count=Count(
                    "saves__user",
                    filter=Q(saves__user_id__in=members_who_saved),
                    distinct=True,
                )
            )
            .select_related("uploaded_by")
            .order_by("-co_save_count", "-created_at")[: limit - len(results)]
        )
        for item in co_saved:
            item.rule_confidence = None
            item.rule_lift = None
            item.also_saved_method = "Co-saved by members"
            results.append(item)
            seen.add(item.id)

    # 3. Embedding similarity fallback for brand-new items
    if len(results) < limit:
        src_emb = ResearchEmbedding.objects.filter(resource=resource).values_list("embedding", flat=True).first()
        if src_emb is not None:
            from pgvector.django import CosineDistance

            sem_neighbors = (
                ResearchEmbedding.objects.exclude(resource_id__in=seen)
                .select_related("resource", "resource__uploaded_by")
                .annotate(distance=CosineDistance("embedding", src_emb))
                .order_by("distance")[: limit - len(results)]
            )
            for emb in sem_neighbors:
                item = emb.resource
                item.co_save_count = 0
                item.rule_confidence = None
                item.rule_lift = None
                item.also_saved_method = "Semantically similar"
                results.append(item)
                seen.add(item.id)

    return results


# ==========================================
# 4. COMMUNITY DETECTION & MEMBER RECOMMENDATIONS
# ==========================================

def compute_member_communities():
    """
    Constructs a weighted researcher collaboration graph (follows, co-saved papers,
    shared research topics, discussion replies/comments) and runs Louvain community
    detection via NetworkX.
    """
    G = nx.Graph()
    profiles = list(
        Profile.objects.filter(user__is_active=True)
        .exclude(role="admin")
        .select_related("user", "department")
        .prefetch_related("topics")
    )
    if not profiles:
        return {"nodes": 0, "edges": 0, "communities_count": 0}

    user_topics = {}
    for prof in profiles:
        G.add_node(prof.user_id)
        user_topics[prof.user_id] = set(prof.topics.values_list("id", flat=True))

    # Edge weights from follows
    for follower_id, followed_id in MemberFollow.objects.values_list("follower_id", "followed_id"):
        if follower_id in G and followed_id in G and follower_id != followed_id:
            w = G[follower_id][followed_id]["weight"] + 2.0 if G.has_edge(follower_id, followed_id) else 2.0
            G.add_edge(follower_id, followed_id, weight=w)

    # Edge weights from co-saved library papers
    paper_savers = defaultdict(list)
    for uid, rid in SavedResearchItem.objects.values_list("user_id", "resource_id"):
        if uid in G:
            paper_savers[rid].append(uid)
    for uids in paper_savers.values():
        unique_uids = list(set(uids))[:40]
        for i in range(len(unique_uids)):
            for j in range(i + 1, len(unique_uids)):
                u, v = unique_uids[i], unique_uids[j]
                w = G[u][v]["weight"] + 1.0 if G.has_edge(u, v) else 1.0
                G.add_edge(u, v, weight=w)

    # Edge weights from shared topics
    uids_list = list(user_topics.keys())
    for i in range(len(uids_list)):
        for j in range(i + 1, len(uids_list)):
            u, v = uids_list[i], uids_list[j]
            shared = len(user_topics[u] & user_topics[v])
            if shared > 0:
                w = G[u][v]["weight"] + 0.8 * shared if G.has_edge(u, v) else 0.8 * shared
                G.add_edge(u, v, weight=w)

    # Edge weights from discussion comments on posts
    for comment_author, post_author in Comment.objects.values_list("author_id", "post__author_id"):
        if comment_author in G and post_author in G and comment_author != post_author:
            w = G[comment_author][post_author]["weight"] + 1.5 if G.has_edge(comment_author, post_author) else 1.5
            G.add_edge(comment_author, post_author, weight=w)

    communities = (
        nx.community.louvain_communities(G, weight="weight", seed=42)
        if G.number_of_edges() > 0
        else [{n} for n in G.nodes()]
    )
    centrality = nx.degree_centrality(G) if G.number_of_nodes() > 1 else {n: 0.0 for n in G.nodes()}

    # Label each community by its dominant research topic
    topic_names_by_user = {
        p.user_id: [t.name for t in p.topics.all()]
        for p in profiles
    }

    MemberCommunity.objects.all().delete()
    rows = []
    for cid, members in enumerate(communities, start=1):
        topic_counter = Counter()
        for uid in members:
            topic_counter.update(topic_names_by_user.get(uid, []))
        top_topics = [t for t, _ in topic_counter.most_common(2)]
        label = " & ".join(top_topics) if top_topics else f"Research Cluster {cid}"
        for uid in members:
            rows.append(
                MemberCommunity(
                    user_id=uid,
                    community_id=cid,
                    community_label=label[:150],
                    centrality_score=round(float(centrality.get(uid, 0.0)), 4),
                )
            )
    if rows:
        MemberCommunity.objects.bulk_create(rows, ignore_conflicts=True)

    return {
        "nodes": G.number_of_nodes(),
        "edges": G.number_of_edges(),
        "communities_count": len(communities),
    }


def get_member_recommendations(user, limit=10):
    """
    Recommends university members to connect with by blending:
      - Semantic profile embedding similarity (pgvector / cosine)
      - Shared topics & free-text research interests
      - Co-saved papers
      - Louvain research community membership (boosting cross-department collaborators!)
    """
    profile = Profile.objects.filter(user=user).select_related("department").prefetch_related("topics").first()
    followed_ids = set(MemberFollow.objects.filter(follower=user).values_list("followed_id", flat=True))

    user_topic_ids = set()
    user_interests = set()
    if profile:
        user_topic_ids = set(profile.topics.values_list("id", flat=True))
        user_topic_ids.update(TopicFollow.objects.filter(user=user).values_list("topic_id", flat=True))
        user_interests = {
            w.lower()
            for w in (profile.research_interests or "").replace(",", " ").split()
            if len(w) > 2
        }

    user_saved_ids = set(SavedResearchItem.objects.filter(user=user).values_list("resource_id", flat=True))
    user_comm = MemberCommunity.objects.filter(user=user).first()

    # Pre-fetch candidate saves & embeddings to avoid N+1 queries
    all_saves = defaultdict(set)
    for uid, rid in SavedResearchItem.objects.values_list("user_id", "resource_id"):
        all_saves[uid].add(rid)

    emb_map = {
        pid: np.array(vec, dtype=np.float32)
        for pid, vec in ProfileEmbedding.objects.values_list("profile_id", "embedding")
    }
    user_emb = emb_map.get(profile.id) if profile else None

    comm_map = {
        mc.user_id: mc for mc in MemberCommunity.objects.all()
    }

    candidates = (
        Profile.objects.exclude(user=user)
        .exclude(user_id__in=followed_ids)
        .filter(user__is_active=True)
        .exclude(role="admin")
        .select_related("user", "department")
        .prefetch_related("topics")
    )

    scored = []
    for cand in candidates:
        cand_topics = set(cand.topics.values_list("id", flat=True))
        common_topics = len(user_topic_ids & cand_topics)

        cand_interests = {
            w.lower()
            for w in (cand.research_interests or "").replace(",", " ").split()
            if len(w) > 2
        }
        common_interests = len(user_interests & cand_interests)
        common_saves = len(user_saved_ids & all_saves.get(cand.user_id, set()))

        sem_sim = 0.0
        if user_emb is not None and cand.id in emb_map:
            sem_sim = float(max(0.0, np.dot(user_emb, emb_map[cand.id])))

        same_comm = (
            user_comm is not None
            and cand.user_id in comm_map
            and comm_map[cand.user_id].community_id == user_comm.community_id
        )
        same_dept = (
            profile is not None
            and profile.department_id is not None
            and profile.department_id == cand.department_id
        )

        score = (
            sem_sim * 5.0
            + common_topics * 2.5
            + common_interests * 1.2
            + common_saves * 1.5
            + (2.0 if same_comm else 0.0)
            + (0.8 if same_dept else 0.0)
        )

        if same_comm and not same_dept:
            cand.match_reason = f"Cross-department collaborator ({comm_map[cand.user_id].community_label})"
        elif common_saves > 0:
            cand.match_reason = f"{common_saves} shared library paper(s) & overlapping interests"
        elif common_topics > 0:
            cand.match_reason = f"{common_topics} shared research topic(s)"
        elif same_dept:
            cand.match_reason = "Colleague in your department"
        else:
            cand.match_reason = "Active Chanakya researcher"

        cand.match_score = round(score, 2)
        scored.append((score, cand))

    scored.sort(key=lambda item: (-item[0], item[1].user.username))
    return [member for _, member in scored[:limit]]
