import operator
import re
from functools import reduce

from django.contrib.auth import get_user_model
from django.contrib.postgres.search import SearchQuery, SearchRank, SearchVector
from django.db.models import (
    Case,
    Count,
    ExpressionWrapper,
    F,
    FloatField,
    OuterRef,
    Q,
    Subquery,
    Value,
    When,
)
from pgvector.django import CosineDistance

from accounts.models import Profile, Topic
from discussions.models import DiscussionPost
from papers.models import ExternalPaper
from research_library.models import ResearchResource
from unified_search.embedding_service import generate_embedding, generate_resource_text, get_embedding_model
from unified_search.models import DiscussionEmbedding, ProfileEmbedding, ResearchEmbedding

User = get_user_model()


def _build_or_search_query(query):
    """
    Build an OR-combined PostgreSQL SearchQuery across meaningful query tokens
    so multi-word scholarly queries rank by term overlap rather than failing
    whenever one word is absent.
    """
    stop = {"the", "and", "for", "with", "from", "that", "this", "into", "what", "how", "are", "using"}
    tokens = [w for w in re.findall(r"[a-zA-Z0-9]{2,}", query or "") if w.lower() not in stop]
    if not tokens:
        return SearchQuery(query, config="english")
    return reduce(operator.or_, [SearchQuery(tok, config="english") for tok in tokens[:10]])


def _safe_query_vector(query):
    try:
        return generate_embedding(query)
    except Exception:
        return None


def search_external_papers(query, mode="hybrid", limit=25):
    """
    Search deduplicated external scholarly papers & RSS articles (ExternalPaper).
    Modes:
      - 'keyword': PostgreSQL full-text search (lexical baseline)
      - 'semantic': pgvector cosine similarity over 384-dim embeddings
      - 'hybrid_no_pr': 0.45 lexical + 0.55 semantic (ablation without PageRank)
      - 'hybrid': 0.35 lexical + 0.50 semantic + 0.15 citation-graph PageRank
    """
    search_query = _build_or_search_query(query)
    vector = (
        SearchVector("title", weight="A", config="english")
        + SearchVector("abstract", weight="B", config="english")
        + SearchVector("venue", weight="C", config="english")
        + SearchVector("doi", weight="A", config="english")
        + SearchVector("arxiv_id", weight="A", config="english")
    )

    qs = (
        ExternalPaper.objects.select_related("library_resource")
        .prefetch_related("topics")
        .annotate(search_vector=vector)
        .annotate(fulltext_relevance=SearchRank("search_vector", search_query))
        .annotate(
            lexical_score=ExpressionWrapper(
                F("fulltext_relevance") / (F("fulltext_relevance") + Value(0.5)),
                output_field=FloatField(),
            )
        )
    )

    if mode == "keyword":
        return (
            qs.filter(
                Q(search_vector=search_query)
                | Q(title__icontains=query)
                | Q(abstract__icontains=query)
                | Q(doi__icontains=query)
                | Q(arxiv_id__icontains=query)
            )
            .annotate(relevance=F("lexical_score"))
            .order_by("-relevance", "-citation_count")[:limit]
        )

    query_vector = _safe_query_vector(query)
    if query_vector is None:
        return qs.annotate(relevance=F("lexical_score")).order_by("-relevance")[:limit]

    qs = qs.annotate(
        semantic_distance=CosineDistance("embedding", query_vector)
    ).annotate(
        semantic_score=Case(
            When(embedding__isnull=True, then=Value(0.0)),
            default=ExpressionWrapper(
                Value(1.0) - F("semantic_distance") / Value(2.0),
                output_field=FloatField(),
            ),
            output_field=FloatField(),
        )
    )

    if mode == "semantic":
        return (
            qs.filter(embedding__isnull=False)
            .annotate(relevance=F("semantic_score"))
            .order_by("-relevance")[:limit]
        )

    if mode == "hybrid_no_pr":
        return (
            qs.annotate(
                relevance=ExpressionWrapper(
                    Value(0.45) * F("lexical_score") + Value(0.55) * F("semantic_score"),
                    output_field=FloatField(),
                )
            )
            .filter(
                Q(search_vector=search_query)
                | Q(title__icontains=query)
                | Q(semantic_score__gte=0.58)
            )
            .order_by("-relevance", "-citation_count")[:limit]
        )

    # Default: Hybrid (Lexical + Semantic + Citation Graph PageRank)
    return (
        qs.annotate(
            relevance=ExpressionWrapper(
                Value(0.35) * F("lexical_score")
                + Value(0.50) * F("semantic_score")
                + Value(0.15) * F("pagerank_score"),
                output_field=FloatField(),
            )
        )
        .filter(
            Q(search_vector=search_query)
            | Q(title__icontains=query)
            | Q(abstract__icontains=query)
            | Q(semantic_score__gte=0.58)
        )
        .order_by("-relevance", "-pagerank_score")[:limit]
    )


def search_research(query, mode="hybrid", limit=25):
    """
    Search items already saved in the university-wide Chanakya Library (ResearchResource).
    """
    search_query = _build_or_search_query(query)
    vector = (
        SearchVector("title", weight="A", config="english")
        + SearchVector("description", weight="B", config="english")
        + SearchVector("doi", weight="A", config="english")
        + SearchVector("arxiv_id", weight="A", config="english")
    )

    base = (
        ResearchResource.objects.select_related("uploaded_by")
        .annotate(member_save_count=Count("saves__user", distinct=True))
        .annotate(search_vector=vector)
        .annotate(fulltext_relevance=SearchRank("search_vector", search_query))
        .annotate(
            lexical_score=ExpressionWrapper(
                F("fulltext_relevance") / (F("fulltext_relevance") + Value(0.5)),
                output_field=FloatField(),
            )
        )
    )

    if mode == "keyword":
        return (
            base.filter(
                Q(search_vector=search_query)
                | Q(title__icontains=query)
                | Q(description__icontains=query)
                | Q(doi__icontains=query)
                | Q(arxiv_id__icontains=query)
            )
            .annotate(relevance=F("lexical_score"))
            .order_by("-relevance", "-member_save_count", "-created_at")[:limit]
        )

    query_vector = _safe_query_vector(query)
    if query_vector is None:
        return base.annotate(relevance=F("lexical_score")).order_by("-relevance")[:limit]

    semantic_subquery = (
        ResearchEmbedding.objects.filter(resource_id=OuterRef("pk"))
        .annotate(distance=CosineDistance("embedding", query_vector))
        .values("distance")[:1]
    )

    qs = base.annotate(
        semantic_distance=Subquery(semantic_subquery, output_field=FloatField())
    ).annotate(
        semantic_score=Case(
            When(semantic_distance__isnull=True, then=Value(0.0)),
            default=ExpressionWrapper(
                Value(1.0) - F("semantic_distance") / Value(2.0),
                output_field=FloatField(),
            ),
            output_field=FloatField(),
        )
    )

    if mode == "semantic":
        return (
            qs.filter(semantic_distance__isnull=False)
            .annotate(relevance=F("semantic_score"))
            .order_by("-relevance", "-member_save_count")[:limit]
        )

    return (
        qs.annotate(
            relevance=ExpressionWrapper(
                Value(0.45) * F("lexical_score") + Value(0.55) * F("semantic_score"),
                output_field=FloatField(),
            )
        )
        .filter(
            Q(search_vector=search_query)
            | Q(title__icontains=query)
            | Q(doi__icontains=query)
            | Q(arxiv_id__icontains=query)
            | Q(semantic_score__gte=0.58)
        )
        .order_by("-relevance", "-member_save_count", "-created_at")[:limit]
    )


def search_discussions(query, mode="hybrid", limit=20):
    """
    Search platform posts and discussions using lexical FTS + semantic pgvector embeddings.
    """
    search_query = _build_or_search_query(query)
    vector = (
        SearchVector("title", weight="A", config="english")
        + SearchVector("content", weight="B", config="english")
    )

    base = (
        DiscussionPost.objects.select_related("author")
        .prefetch_related("tags")
        .annotate(
            upvote_total=Count("votes", distinct=True),
            comment_total=Count("comments", distinct=True),
        )
        .annotate(search_vector=vector)
        .annotate(fulltext_relevance=SearchRank("search_vector", search_query))
        .annotate(
            lexical_score=ExpressionWrapper(
                F("fulltext_relevance") / (F("fulltext_relevance") + Value(0.5)),
                output_field=FloatField(),
            )
        )
    )

    if mode == "keyword":
        return (
            base.filter(
                Q(search_vector=search_query)
                | Q(title__icontains=query)
                | Q(content__icontains=query)
                | Q(tags__name__icontains=query)
            )
            .distinct()
            .annotate(relevance=F("lexical_score"))
            .order_by("-relevance", "-upvote_total", "-created_at")[:limit]
        )

    query_vector = _safe_query_vector(query)
    if query_vector is None:
        return base.annotate(relevance=F("lexical_score")).order_by("-relevance")[:limit]

    sem_sub = (
        DiscussionEmbedding.objects.filter(post_id=OuterRef("pk"))
        .annotate(distance=CosineDistance("embedding", query_vector))
        .values("distance")[:1]
    )

    qs = base.annotate(
        semantic_distance=Subquery(sem_sub, output_field=FloatField())
    ).annotate(
        semantic_score=Case(
            When(semantic_distance__isnull=True, then=Value(0.0)),
            default=ExpressionWrapper(
                Value(1.0) - F("semantic_distance") / Value(2.0),
                output_field=FloatField(),
            ),
            output_field=FloatField(),
        )
    )

    if mode == "semantic":
        return (
            qs.filter(semantic_distance__isnull=False)
            .annotate(relevance=F("semantic_score"))
            .order_by("-relevance")[:limit]
        )

    return (
        qs.annotate(
            relevance=ExpressionWrapper(
                Value(0.45) * F("lexical_score") + Value(0.55) * F("semantic_score"),
                output_field=FloatField(),
            )
        )
        .filter(
            Q(search_vector=search_query)
            | Q(title__icontains=query)
            | Q(content__icontains=query)
            | Q(tags__name__icontains=query)
            | Q(semantic_score__gte=0.58)
        )
        .distinct()
        .order_by("-relevance", "-upvote_total", "-created_at")[:limit]
    )


def search_members(query, mode="hybrid", limit=20):
    """
    Search university members who work in a research area (name, department,
    bio, free-text interests, topics, and semantic profile embeddings).
    """
    search_query = _build_or_search_query(query)
    vector = (
        SearchVector("username", weight="A", config="english")
        + SearchVector("first_name", weight="B", config="english")
        + SearchVector("last_name", weight="B", config="english")
        + SearchVector("profile__research_interests", weight="A", config="english")
        + SearchVector("profile__bio", weight="B", config="english")
    )

    base = (
        User.objects.filter(is_active=True, profile__isnull=False)
        .select_related("profile", "profile__department", "profile__department__school")
        .prefetch_related("profile__topics")
        .annotate(search_vector=vector)
        .annotate(fulltext_relevance=SearchRank("search_vector", search_query))
        .annotate(
            lexical_score=ExpressionWrapper(
                F("fulltext_relevance") / (F("fulltext_relevance") + Value(0.5)),
                output_field=FloatField(),
            )
        )
    )

    if mode == "keyword":
        return (
            base.filter(
                Q(search_vector=search_query)
                | Q(username__icontains=query)
                | Q(first_name__icontains=query)
                | Q(last_name__icontains=query)
                | Q(profile__bio__icontains=query)
                | Q(profile__research_interests__icontains=query)
                | Q(profile__topics__name__icontains=query)
                | Q(profile__department__name__icontains=query)
            )
            .distinct()
            .annotate(relevance=F("lexical_score"))
            .order_by("-relevance", "username")[:limit]
        )

    query_vector = _safe_query_vector(query)
    if query_vector is None:
        return base.annotate(relevance=F("lexical_score")).order_by("-relevance")[:limit]

    sem_sub = (
        ProfileEmbedding.objects.filter(profile__user_id=OuterRef("pk"))
        .annotate(distance=CosineDistance("embedding", query_vector))
        .values("distance")[:1]
    )

    qs = base.annotate(
        semantic_distance=Subquery(sem_sub, output_field=FloatField())
    ).annotate(
        semantic_score=Case(
            When(semantic_distance__isnull=True, then=Value(0.0)),
            default=ExpressionWrapper(
                Value(1.0) - F("semantic_distance") / Value(2.0),
                output_field=FloatField(),
            ),
            output_field=FloatField(),
        )
    )

    if mode == "semantic":
        return (
            qs.filter(semantic_distance__isnull=False)
            .annotate(relevance=F("semantic_score"))
            .order_by("-relevance")[:limit]
        )

    return (
        qs.annotate(
            relevance=ExpressionWrapper(
                Value(0.45) * F("lexical_score") + Value(0.55) * F("semantic_score"),
                output_field=FloatField(),
            )
        )
        .filter(
            Q(search_vector=search_query)
            | Q(profile__bio__icontains=query)
            | Q(profile__research_interests__icontains=query)
            | Q(profile__topics__name__icontains=query)
            | Q(profile__department__name__icontains=query)
            | Q(semantic_score__gte=0.58)
        )
        .distinct()
        .order_by("-relevance", "username")[:limit]
    )


def search_topics(query):
    search_query = SearchQuery(query, config="english")
    vector = (
        SearchVector("name", weight="A", config="english")
        + SearchVector("description", weight="B", config="english")
    )
    return (
        Topic.objects.annotate(search_vector=vector)
        .annotate(relevance=SearchRank("search_vector", search_query))
        .filter(Q(search_vector=search_query) | Q(name__icontains=query))
        .order_by("-relevance", "name")
    )


def batch_generate_platform_embeddings(batch_size=64):
    """
    Batch-generate pgvector embeddings for ResearchResource, DiscussionPost, and Profile.
    """
    model = get_embedding_model()
    counts = {"resources": 0, "discussions": 0, "profiles": 0}

    # 1. ResearchResource embeddings
    existing_res_ids = set(ResearchEmbedding.objects.values_list("resource_id", flat=True))
    res_missing = [r for r in ResearchResource.objects.all() if r.id not in existing_res_ids]
    if res_missing:
        texts = [generate_resource_text(r) or r.title for r in res_missing]
        vecs = model.encode(texts, batch_size=batch_size, normalize_embeddings=True, show_progress_bar=False)
        ResearchEmbedding.objects.bulk_create(
            [ResearchEmbedding(resource=r, embedding=v.tolist()) for r, v in zip(res_missing, vecs)],
            ignore_conflicts=True,
            batch_size=200,
        )
        counts["resources"] = len(res_missing)

    # 2. DiscussionPost embeddings
    existing_post_ids = set(DiscussionEmbedding.objects.values_list("post_id", flat=True))
    posts_missing = list(
        DiscussionPost.objects.exclude(id__in=existing_post_ids).prefetch_related("tags")
    )
    if posts_missing:
        texts = [
            f"{p.title}. {p.content[:800]} {' '.join(t.name for t in p.tags.all())}".strip()
            for p in posts_missing
        ]
        vecs = model.encode(texts, batch_size=batch_size, normalize_embeddings=True, show_progress_bar=False)
        DiscussionEmbedding.objects.bulk_create(
            [DiscussionEmbedding(post=p, embedding=v.tolist()) for p, v in zip(posts_missing, vecs)],
            ignore_conflicts=True,
            batch_size=200,
        )
        counts["discussions"] = len(posts_missing)

    # 3. Profile embeddings
    existing_prof_ids = set(ProfileEmbedding.objects.values_list("profile_id", flat=True))
    profs_missing = list(
        Profile.objects.exclude(id__in=existing_prof_ids)
        .select_related("user", "department")
        .prefetch_related("topics")
    )
    if profs_missing:
        texts = [
            " ".join(
                filter(
                    None,
                    [
                        p.user.get_full_name() or p.user.username,
                        p.get_role_display(),
                        p.department.name if p.department else "",
                        p.research_interests,
                        p.bio,
                        " ".join(t.name for t in p.topics.all()),
                    ],
                )
            ).strip()
            or p.user.username
            for p in profs_missing
        ]
        vecs = model.encode(texts, batch_size=batch_size, normalize_embeddings=True, show_progress_bar=False)
        ProfileEmbedding.objects.bulk_create(
            [ProfileEmbedding(profile=p, embedding=v.tolist()) for p, v in zip(profs_missing, vecs)],
            ignore_conflicts=True,
            batch_size=200,
        )
        counts["profiles"] = len(profs_missing)

    return counts
