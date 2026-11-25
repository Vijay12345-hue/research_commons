from django.conf import settings
from django.db import models
from django.utils import timezone
from pgvector.django import VectorField


class RawIngestionBatch(models.Model):
    """
    Tracks every incremental batch fetch from external scholarly APIs and RSS feeds.
    Raw payloads are persisted unchanged in MinIO before transformation.
    """

    SOURCE_CHOICES = [
        ("openalex", "OpenAlex"),
        ("arxiv", "arXiv"),
        ("crossref", "Crossref"),
        ("rss", "Curated RSS Feed"),
    ]

    STATUS_CHOICES = [
        ("running", "Running"),
        ("completed", "Completed"),
        ("failed", "Failed"),
    ]

    source = models.CharField(max_length=30, choices=SOURCE_CHOICES, db_index=True)
    query_or_feed = models.CharField(max_length=300)
    raw_minio_key = models.CharField(max_length=500, blank=True)
    watermark_date = models.DateField(null=True, blank=True, db_index=True)
    records_fetched = models.PositiveIntegerField(default=0)
    records_inserted = models.PositiveIntegerField(default=0)
    records_merged = models.PositiveIntegerField(default=0)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="running")
    error_message = models.TextField(blank=True)
    started_at = models.DateTimeField(default=timezone.now)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-started_at"]
        verbose_name = "Raw Ingestion Batch"
        verbose_name_plural = "Raw Ingestion Batches"

    def __str__(self):
        return f"{self.source} | {self.query_or_feed[:40]} ({self.status})"


class ExternalPaper(models.Model):
    """
    Canonical deduplicated scholarly paper or research article from external open-access sources.
    When the same paper appears across multiple sources (e.g. OpenAlex + arXiv), it is stored
    once with all provenance sources listed in `sources`.
    """

    SOURCE_CHOICES = [
        ("openalex", "OpenAlex"),
        ("arxiv", "arXiv"),
        ("crossref", "Crossref"),
        ("rss", "Curated RSS Feed"),
    ]

    canonical_key = models.CharField(max_length=255, unique=True, db_index=True)
    title = models.CharField(max_length=500)
    normalized_title = models.CharField(max_length=500, db_index=True)
    abstract = models.TextField(blank=True)
    authors = models.JSONField(default=list, blank=True)
    normalized_authors = models.JSONField(default=list, blank=True)
    venue = models.CharField(max_length=300, blank=True)
    published_date = models.DateField(null=True, blank=True, db_index=True)
    publication_year = models.PositiveIntegerField(null=True, blank=True, db_index=True)

    doi = models.CharField(max_length=255, blank=True, db_index=True)
    arxiv_id = models.CharField(max_length=100, blank=True, db_index=True)
    openalex_id = models.CharField(max_length=120, blank=True, db_index=True)
    url = models.URLField(max_length=500, blank=True)

    primary_source = models.CharField(max_length=30, choices=SOURCE_CHOICES, db_index=True)
    sources = models.JSONField(default=list, blank=True)
    source_ids = models.JSONField(default=dict, blank=True)
    keywords = models.JSONField(default=list, blank=True)

    topics = models.ManyToManyField(
        "accounts.Topic",
        blank=True,
        related_name="external_papers",
    )

    citation_count = models.PositiveIntegerField(default=0, db_index=True)
    pagerank_score = models.FloatField(default=0.0, db_index=True)
    raw_minio_key = models.CharField(max_length=500, blank=True)
    embedding = VectorField(dimensions=384, null=True, blank=True)

    # Optional link if also saved inside the Chanakya university library
    library_resource = models.ForeignKey(
        "research_library.ResearchResource",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="external_records",
    )

    ingested_at = models.DateTimeField(default=timezone.now, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-pagerank_score", "-citation_count", "-ingested_at"]
        indexes = [
            models.Index(fields=["primary_source", "-publication_year"], name="extpaper_src_yr_idx"),
            models.Index(fields=["-pagerank_score", "-citation_count"], name="extpaper_rank_idx"),
        ]

    def __str__(self):
        return self.title[:80]

    @property
    def authors_display(self):
        if not self.authors:
            return "Unknown authors"
        if len(self.authors) <= 4:
            return ", ".join(self.authors)
        return ", ".join(self.authors[:4]) + f" +{len(self.authors) - 4} more"


class PaperCitation(models.Model):
    """
    Directed citation edge: citing_paper -> cited_paper (or unresolved external OpenAlex ID).
    Used to construct the citation graph and compute PageRank scores.
    """

    citing_paper = models.ForeignKey(
        ExternalPaper,
        on_delete=models.CASCADE,
        related_name="outgoing_citations",
    )
    cited_paper = models.ForeignKey(
        ExternalPaper,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="incoming_citations",
    )
    cited_external_id = models.CharField(max_length=120, blank=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["citing_paper", "cited_external_id"],
                condition=~models.Q(cited_external_id=""),
                name="unique_citing_external_ref",
            ),
        ]
        indexes = [
            models.Index(fields=["citing_paper", "cited_paper"], name="citation_edge_idx"),
        ]

    def __str__(self):
        target = self.cited_paper.title[:40] if self.cited_paper else self.cited_external_id
        return f"{self.citing_paper.title[:35]} -> {target}"


class DuplicateCandidateLink(models.Model):
    """
    Audit log of cross-source deduplication & entity resolution decisions
    (exact DOI/arXiv match or MinHash+LSH near-duplicate detection).
    """

    METHOD_CHOICES = [
        ("exact_doi", "Exact DOI"),
        ("exact_arxiv", "Exact arXiv ID"),
        ("minhash_lsh", "MinHash + LSH"),
        ("title_author_fuzzy", "Title + Author Resolution"),
    ]

    canonical_paper = models.ForeignKey(
        ExternalPaper,
        on_delete=models.CASCADE,
        related_name="merged_duplicates",
    )
    merged_source = models.CharField(max_length=50)
    merged_external_id = models.CharField(max_length=255, blank=True)
    merged_title = models.CharField(max_length=500)
    method = models.CharField(max_length=30, choices=METHOD_CHOICES)
    similarity_score = models.FloatField(default=1.0)
    detected_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-detected_at"]

    def __str__(self):
        return f"{self.method} ({self.similarity_score:.2f}) -> {self.canonical_paper.title[:40]}"
