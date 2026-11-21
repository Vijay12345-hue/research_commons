
import logging

from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver

from research_library.models import ResearchResource
from unified_search.embedding_service import generate_embedding, generate_resource_text
from unified_search.models import ResearchEmbedding


logger = logging.getLogger(__name__)


@receiver(post_save, sender=ResearchResource)
def create_or_update_research_embedding(sender, instance, using, **kwargs):

    def generate_and_save():
        try:
            resource_text = generate_resource_text(instance)

            if not resource_text.strip():
                ResearchEmbedding.objects.using(using).filter(
                    resource_id=instance.pk
                ).delete()
                return

            embedding = generate_embedding(resource_text)

            ResearchEmbedding.objects.using(using).update_or_create(
                resource_id=instance.pk,
                defaults={"embedding": embedding},
            )

            logger.info(
                "Semantic embedding generated for resource: %s",
                instance.title,
            )

        except Exception:
            logger.exception(
                "Failed to generate embedding for resource: %s",
                instance.title,
            )

    transaction.on_commit(generate_and_save, using=using)
