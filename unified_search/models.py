from django.conf import settings
from django.db import models
from pgvector.django import VectorField

from research_library.models import ResearchResource


class SearchHistory(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="search_history"
    )
    query = models.CharField(max_length=255)
    category = models.CharField(max_length=30, default="all")
    searched_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-searched_at"]
        verbose_name_plural = "Search histories"

    def __str__(self):
        return f"{self.user.username}: {self.query}"


class ResearchEmbedding(models.Model):
    resource = models.OneToOneField(
        ResearchResource,
        on_delete=models.CASCADE,
        related_name="semantic_embedding"
    )
    embedding = VectorField(dimensions=384)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Embedding for {self.resource.title}"


class DiscussionEmbedding(models.Model):
    post = models.OneToOneField(
        "discussions.DiscussionPost",
        on_delete=models.CASCADE,
        related_name="semantic_embedding",
    )
    embedding = VectorField(dimensions=384)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Embedding for post: {self.post.title[:40]}"


class ProfileEmbedding(models.Model):
    profile = models.OneToOneField(
        "accounts.Profile",
        on_delete=models.CASCADE,
        related_name="semantic_embedding",
    )
    embedding = VectorField(dimensions=384)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Embedding for member: {self.profile.user.username}"