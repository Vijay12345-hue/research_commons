from django.db import models
from django.utils import timezone


class WarehouseRefreshLog(models.Model):
    """
    Tracks ETL exports from PostgreSQL operational tables into the Parquet star-schema
    data warehouse (local + MinIO warehouse/ prefix) queried by DuckDB in F9.
    """

    STATUS_CHOICES = [
        ("running", "Running"),
        ("completed", "Completed"),
        ("failed", "Failed"),
    ]

    started_at = models.DateTimeField(default=timezone.now)
    completed_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="running")
    tables_written = models.JSONField(default=list, blank=True)
    row_counts = models.JSONField(default=dict, blank=True)
    minio_synced = models.BooleanField(default=False)
    error_message = models.TextField(blank=True)

    class Meta:
        ordering = ["-started_at"]

    def __str__(self):
        return f"Warehouse Refresh {self.started_at:%Y-%m-%d %H:%M} ({self.status})"


class TopicCluster(models.Model):
    """
    Hierarchical agglomerative clustering output over research topic embeddings
    for F9 Institutional Analytics.
    """

    topic = models.OneToOneField(
        "accounts.Topic",
        on_delete=models.CASCADE,
        related_name="cluster_assignment",
    )
    cluster_id = models.PositiveIntegerField(db_index=True)
    cluster_label = models.CharField(max_length=150)
    parent_distance = models.FloatField(default=0.0)
    computed_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["cluster_id", "topic__name"]

    def __str__(self):
        return f"{self.topic.name} -> Cluster {self.cluster_id}: {self.cluster_label}"
