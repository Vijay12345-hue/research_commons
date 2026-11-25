from django.contrib import admin

from .models import AssociationRule, MemberCommunity


@admin.register(AssociationRule)
class AssociationRuleAdmin(admin.ModelAdmin):
    list_display = ("antecedent", "consequent", "support", "confidence", "lift", "co_save_count")
    ordering = ("-lift", "-confidence")


@admin.register(MemberCommunity)
class MemberCommunityAdmin(admin.ModelAdmin):
    list_display = ("user", "community_id", "community_label", "centrality_score")
    list_filter = ("community_id", "community_label")
