from django.contrib import admin

from .models import ActivityEvent, AnomalyFlag, TopicTrendSnapshot


@admin.register(ActivityEvent)
class ActivityEventAdmin(admin.ModelAdmin):
    list_display = ("user", "event_type", "topic", "created_at")
    list_filter = ("event_type", "topic")


@admin.register(TopicTrendSnapshot)
class TopicTrendSnapshotAdmin(admin.ModelAdmin):
    list_display = ("topic", "window_days", "current_count", "sketch_estimate", "baseline_mean", "z_score", "is_spike")
    list_filter = ("is_spike", "window_days")


@admin.register(AnomalyFlag)
class AnomalyFlagAdmin(admin.ModelAdmin):
    list_display = ("user", "flag_type", "severity", "anomaly_score", "status", "created_at")
    list_filter = ("severity", "status", "flag_type")
