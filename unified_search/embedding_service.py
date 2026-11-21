from functools import lru_cache

from sentence_transformers import SentenceTransformer


MODEL_NAME = "sentence-transformers/all-MiniLM-L6-v2"


@lru_cache(maxsize=1)
def get_embedding_model():
    """
    Load the embedding model once and reuse it.
    """
    return SentenceTransformer(MODEL_NAME)


def generate_embedding(text):
    """
    Convert text into a normalized 384-dimensional vector.
    """
    if not text or not text.strip():
        raise ValueError("Text cannot be empty.")

    model = get_embedding_model()

    embedding = model.encode(
        text,
        normalize_embeddings=True
    )

    return embedding.tolist()


def generate_resource_text(resource):
    """
    Prepare research resource information for embedding.
    """
    parts = [
        resource.title or "",
        resource.description or "",
        resource.resource_type or "",
        resource.doi or "",
        resource.arxiv_id or "",
    ]

    return " ".join(
        part.strip()
        for part in parts
        if part and part.strip()
    )
from pgvector.django import CosineDistance

from unified_search.models import ResearchEmbedding


def semantic_search(query, limit=10):
    """
    Find research resources using vector cosine similarity.
    """
    if not query or not query.strip():
        return ResearchEmbedding.objects.none()

    query_vector = generate_embedding(query)

    results = (
        ResearchEmbedding.objects
        .select_related("resource", "resource__uploaded_by")
        .annotate(
            distance=CosineDistance(
                "embedding",
                query_vector
            )
        )
        .order_by("distance")[:limit]
    )

    return results