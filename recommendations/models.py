from django.conf import settings
from django.db import models

from research_library.models import ResearchResource


class AssociationRule(models.Model):
    """
    Mined FP-Growth association rule over member save baskets:
    antecedent_resource -> consequent_resource ('Members who saved this also saved').
    """

    antecedent = models.ForeignKey(
        ResearchResource,
        on_delete=models.CASCADE,
        related_name="outgoing_rules",
    )
    consequent = models.ForeignKey(
        ResearchResource,
        on_delete=models.CASCADE,
        related_name="incoming_rules",
    )
    support = models.FloatField()
    confidence = models.FloatField()
    lift = models.FloatField()
    co_save_count = models.PositiveIntegerField(default=0)
    computed_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-lift", "-confidence", "-co_save_count"]
        constraints = [
            models.UniqueConstraint(
                fields=["antecedent", "consequent"],
                name="unique_association_rule_pair",
            )
        ]

    def __str__(self):
        return (
            f"{self.antecedent.title[:30]} => {self.consequent.title[:30]} "
            f"(conf={self.confidence:.2f}, lift={self.lift:.2f})"
        )


class MemberCommunity(models.Model):
    """
    Community assignment from Louvain / modularity detection over the university
    researcher graph (follows, co-saved papers, shared topics, discussion interactions).
    """

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="research_community",
    )
    community_id = models.PositiveIntegerField(db_index=True)
    community_label = models.CharField(max_length=150, blank=True)
    centrality_score = models.FloatField(default=0.0)
    computed_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["community_id", "-centrality_score"]

    def __str__(self):
        return f"{self.user.username} -> Community {self.community_id} ({self.community_label})"
