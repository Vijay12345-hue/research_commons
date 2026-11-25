import json

from django.core.management.base import BaseCommand

from papers.ingestion_service import run_full_external_ingestion


class Command(BaseCommand):
    help = "Run F4 batch external ingestion from OpenAlex, arXiv, and curated RSS feeds into MinIO + PostgreSQL."

    def add_arguments(self, parser):
        parser.add_argument(
            "--per-openalex",
            type=int,
            default=50,
            help="Max papers to fetch per OpenAlex topic query (default: 50).",
        )
        parser.add_argument(
            "--per-arxiv",
            type=int,
            default=20,
            help="Max papers to fetch per arXiv query (default: 20).",
        )
        parser.add_argument(
            "--full",
            action="store_true",
            help="Ignore previous watermarks and run a full refresh instead of incremental.",
        )

    def handle(self, *args, **options):
        self.stdout.write(self.style.NOTICE("Starting F4 external content ingestion (OpenAlex + arXiv + RSS)..."))
        summary = run_full_external_ingestion(
            per_openalex_topic=options["per_openalex"],
            per_arxiv_topic=options["per_arxiv"],
            incremental=not options["full"],
        )
        self.stdout.write(self.style.SUCCESS("External ingestion completed!"))
        self.stdout.write(json.dumps(summary, indent=2, default=str))
