from django.contrib import admin

from .models import TopicCluster, WarehouseRefreshLog


@admin.register(WarehouseRefreshLog)
class WarehouseRefreshLogAdmin(admin.ModelAdmin):
    list_display = ("started_at", "completed_at", "status", "minio_synced")
    list_filter = ("status", "minio_synced")


@admin.register(TopicCluster)
class TopicClusterAdmin(admin.ModelAdmin):
    list_display = ("topic", "cluster_id", "cluster_label", "parent_distance")
    list_filter = ("cluster_id", "cluster_label")
