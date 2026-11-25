from django.conf import settings
from django.db import models
from django.utils import timezone
from pgvector.django import VectorField


class DocumentChunk(models.Model):
    """
    Passage-level chunk extracted from uploaded PDFs (MinIO processed text) or
    ingested ExternalPaper abstracts, indexed with 384-dim pgvector embeddings for F8 RAG.
    """

    SOURCE_KIND_CHOICES = [
        ("library_resource", "Chanakya Library"),
        ("external_paper", "External Scholarly Paper"),
    ]

    source_kind = models.CharField(max_length=30, choices=SOURCE_KIND_CHOICES, db_index=True)
    resource = models.ForeignKey(
        "research_library.ResearchResource",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="rag_chunks",
    )
    external_paper = models.ForeignKey(
        "papers.ExternalPaper",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="rag_chunks",
    )
    chunk_index = models.PositiveIntegerField(default=0)
    title = models.CharField(max_length=500)
    text = models.TextField()
    citation_label = models.CharField(max_length=255, blank=True)
    source_url = models.URLField(max_length=500, blank=True)
    embedding = VectorField(dimensions=384, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["id"]
        indexes = [
            models.Index(fields=["source_kind", "chunk_index"], name="chunk_kind_idx"),
        ]

    def __str__(self):
        return f"[{self.source_kind}] {self.title[:50]} #{self.chunk_index}"


class AssistantQueryLog(models.Model):
    """
    Audit history of F8 Research Assistant questions, grounded answers, and retrieved passages.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="assistant_queries",
    )
    question = models.TextField()
    answer = models.TextField()
    citations = models.JSONField(default=list, blank=True)
    backend_used = models.CharField(max_length=50, default="extractive_rag")
    latency_ms = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.user.username}: {self.question[:50]}"
