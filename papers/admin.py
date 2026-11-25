from django.contrib import admin

from .models import DuplicateCandidateLink, ExternalPaper, PaperCitation, RawIngestionBatch


@admin.register(RawIngestionBatch)
class RawIngestionBatchAdmin(admin.ModelAdmin):
    list_display = ("source", "query_or_feed", "records_fetched", "records_inserted", "records_merged", "status", "started_at")
    list_filter = ("source", "status")
    search_fields = ("query_or_feed", "raw_minio_key")


@admin.register(ExternalPaper)
class ExternalPaperAdmin(admin.ModelAdmin):
    list_display = ("title", "primary_source", "publication_year", "citation_count", "pagerank_score", "sources")
    list_filter = ("primary_source", "publication_year")
    search_fields = ("title", "doi", "arxiv_id", "openalex_id")


@admin.register(PaperCitation)
class PaperCitationAdmin(admin.ModelAdmin):
    list_display = ("citing_paper", "cited_paper", "cited_external_id")


@admin.register(DuplicateCandidateLink)
class DuplicateCandidateLinkAdmin(admin.ModelAdmin):
    list_display = ("canonical_paper", "merged_source", "method", "similarity_score", "detected_at")
    list_filter = ("method", "merged_source")
