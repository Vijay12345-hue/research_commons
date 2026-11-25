from django.contrib import admin

from .models import AssistantQueryLog, DocumentChunk


@admin.register(DocumentChunk)
class DocumentChunkAdmin(admin.ModelAdmin):
    list_display = ("title", "source_kind", "chunk_index", "created_at")
    list_filter = ("source_kind",)
    search_fields = ("title", "text")


@admin.register(AssistantQueryLog)
class AssistantQueryLogAdmin(admin.ModelAdmin):
    list_display = ("user", "question", "backend_used", "latency_ms", "created_at")
    list_filter = ("backend_used",)
