from django.conf import settings
from django.db import models
from django.utils import timezone


class ActivityEvent(models.Model):
    """
    Unified event stream capturing member interactions across the platform.
    Feeds F7 sliding-window trend/spike detection, anomaly detection, and F9 star schema.
    """

    EVENT_TYPES = [
        ("view", "Paper / Resource View"),
        ("save", "Library Save"),
        ("search", "Search Query"),
        ("post", "Discussion Post"),
        ("comment", "Discussion Comment"),
        ("upvote", "Post Upvote"),
        ("follow", "Member Follow"),
        ("assistant_query", "Research Assistant Query"),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="activity_events",
    )
    event_type = models.CharField(max_length=30, choices=EVENT_TYPES, db_index=True)
    topic = models.ForeignKey(
        "accounts.Topic",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="activity_events",
    )
    resource = models.ForeignKey(
        "research_library.ResearchResource",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="activity_events",
    )
    external_paper = models.ForeignKey(
        "papers.ExternalPaper",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="activity_events",
    )
    post = models.ForeignKey(
        "discussions.DiscussionPost",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="activity_events",
    )
    query_text = models.CharField(max_length=255, blank=True)
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["event_type", "-created_at"], name="act_type_time_idx"),
            models.Index(fields=["topic", "-created_at"], name="act_topic_time_idx"),
            models.Index(fields=["user", "-created_at"], name="act_user_time_idx"),
        ]

    def __str__(self):
        return f"{self.user.username} | {self.event_type} @ {self.created_at:%Y-%m-%d}"


class TopicTrendSnapshot(models.Model):
    """
    Sliding-window trend and spike detection output per research topic.
    Compares current sliding window volume against historical baseline mean/std.
    """

    topic = models.ForeignKey(
        "accounts.Topic",
        on_delete=models.CASCADE,
        related_name="trend_snapshots",
    )
    window_days = models.PositiveIntegerField(default=14)
    current_count = models.PositiveIntegerField(default=0)
    sketch_estimate = models.PositiveIntegerField(default=0)
    baseline_mean = models.FloatField(default=0.0)
    baseline_std = models.FloatField(default=0.0)
    z_score = models.FloatField(default=0.0, db_index=True)
    growth_rate = models.FloatField(default=0.0)
    is_spike = models.BooleanField(default=False, db_index=True)
    computed_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-is_spike", "-z_score", "-current_count"]

    def __str__(self):
        flag = " [SPIKE]" if self.is_spike else ""
        return f"{self.topic.name}: {self.current_count} (z={self.z_score:.2f}){flag}"


class AnomalyFlag(models.Model):
    """
    Admin monitoring alert for spam accounts or abnormal platform behavior,
    produced by Isolation Forest + statistical burst / duplicate detectors.
    """

    SEVERITY_CHOICES = [
        ("low", "Low"),
        ("medium", "Medium"),
        ("high", "High"),
    ]

    STATUS_CHOICES = [
        ("open", "Open"),
        ("reviewed", "Reviewed"),
        ("dismissed", "Dismissed"),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="anomaly_flags",
    )
    flag_type = models.CharField(max_length=60, db_index=True)
    severity = models.CharField(max_length=20, choices=SEVERITY_CHOICES, default="medium")
    anomaly_score = models.FloatField(default=0.0)
    reason = models.TextField()
    evidence = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="open", db_index=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-anomaly_score", "-created_at"]

    def __str__(self):
        return f"{self.user.username} - {self.flag_type} ({self.severity})"
