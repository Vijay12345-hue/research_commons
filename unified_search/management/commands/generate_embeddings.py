from django.core.management.base import BaseCommand

from research_library.models import ResearchResource
from unified_search.embedding_service import (
    generate_embedding,
    generate_resource_text,
)
from unified_search.models import ResearchEmbedding


class Command(BaseCommand):
    help = "Generate and store embeddings for research resources."

    def handle(self, *args, **options):
        resources = ResearchResource.objects.all().iterator(
            chunk_size=50
        )

        created_count = 0
        updated_count = 0
        skipped_count = 0

        for resource in resources:
            text = generate_resource_text(resource)

            if not text.strip():
                skipped_count += 1
                continue

            vector = generate_embedding(text)

            _, created = ResearchEmbedding.objects.update_or_create(
                resource=resource,
                defaults={
                    "embedding": vector
                }
            )

            if created:
                created_count += 1
            else:
                updated_count += 1

            self.stdout.write(
                f"Processed: {resource.title}"
            )

        self.stdout.write(
            self.style.SUCCESS(
                "\nEmbedding generation completed!"
                f"\nCreated: {created_count}"
                f"\nUpdated: {updated_count}"
                f"\nSkipped: {skipped_count}"
            )
        )