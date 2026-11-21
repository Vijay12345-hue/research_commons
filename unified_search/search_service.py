
from django.db.models import (
    Case,
    ExpressionWrapper,
    F,
    FloatField,
    OuterRef,
    Subquery,
    Value,
    When,
)

from pgvector.django import CosineDistance

from unified_search.embedding_service import generate_embedding
from unified_search.models import ResearchEmbedding

from django.contrib.auth import get_user_model
from django.contrib.postgres.search import (
    SearchQuery,
    SearchRank,
    SearchVector,
)
from django.db.models import Q

from accounts.models import Profile, Topic
from discussions.models import DiscussionPost
from research_library.models import ResearchResource


User = get_user_model()


def search_research(query):
    search_query = SearchQuery(query, config="english")

    vector = (
        SearchVector("title", weight="A", config="english")
        + SearchVector("description", weight="B", config="english")
        + SearchVector("doi", weight="A", config="english")
        + SearchVector("arxiv_id", weight="A", config="english")
    )

    query_vector = generate_embedding(query)

    semantic_subquery = (
        ResearchEmbedding.objects
        .filter(resource_id=OuterRef("pk"))
        .annotate(
            distance=CosineDistance("embedding", query_vector)
        )
        .values("distance")[:1]
    )

    results = (
        ResearchResource.objects
        .annotate(search_vector=vector)
        .annotate(
            fulltext_relevance=SearchRank(
                "search_vector",
                search_query
            )
        )
        .annotate(
            semantic_distance=Subquery(
                semantic_subquery,
                output_field=FloatField()
            )
        )
        .annotate(
            lexical_score=ExpressionWrapper(
                F("fulltext_relevance")
                / (F("fulltext_relevance") + Value(1.0)),
                output_field=FloatField()
            )
        )
        .annotate(
            semantic_score=Case(
                When(
                    semantic_distance__isnull=True,
                    then=Value(0.0)
                ),
                default=ExpressionWrapper(
                    Value(1.0) - F("semantic_distance") / Value(2.0),
                    output_field=FloatField()
                ),
                output_field=FloatField()
            )
        )
        .annotate(
            relevance=ExpressionWrapper(
                Value(0.5) * F("lexical_score")
                + Value(0.5) * F("semantic_score"),
                output_field=FloatField()
            )
        )
        .filter(
            Q(search_vector=search_query)
            | Q(title__icontains=query)
            | Q(doi__icontains=query)
            | Q(arxiv_id__icontains=query)
            | Q(semantic_distance__isnull=False)
        )
        .select_related("uploaded_by")
        .order_by("-relevance", "-created_at")
    )

    return results


def search_discussions(query):
    search_query = SearchQuery(query, config="english")

    vector = (
        SearchVector("title", weight="A", config="english")
        + SearchVector("content", weight="B", config="english")
    )

    return (
        DiscussionPost.objects
        .annotate(search_vector=vector)
        .annotate(relevance=SearchRank("search_vector", search_query))
        .filter(
            Q(search_vector=search_query)
            | Q(title__icontains=query)
            | Q(content__icontains=query)
            | Q(tags__name__icontains=query)
        )
        .select_related("author")
        .prefetch_related("tags")
        .distinct()
        .order_by("-relevance", "-created_at")
    )


def search_members(query):
    search_query = SearchQuery(query, config="english")

    vector = (
        SearchVector("username", weight="A", config="english")
        + SearchVector("first_name", weight="B", config="english")
        + SearchVector("last_name", weight="B", config="english")
    )

    return (
        User.objects
        .filter(is_active=True)
        .annotate(search_vector=vector)
        .annotate(relevance=SearchRank("search_vector", search_query))
        .filter(
            Q(search_vector=search_query)
            | Q(profile__bio__icontains=query)
            | Q(profile__research_interests__icontains=query)
        )
        .select_related("profile")
        .distinct()
        .order_by("-relevance", "username")
    )


def search_topics(query):
    search_query = SearchQuery(query, config="english")

    vector = (
        SearchVector("name", weight="A", config="english")
        + SearchVector("description", weight="B", config="english")
    )

    return (
        Topic.objects
        .annotate(search_vector=vector)
        .annotate(relevance=SearchRank("search_vector", search_query))
        .filter(
            Q(search_vector=search_query)
            | Q(name__icontains=query)
        )
        .order_by("-relevance", "name")
    )
