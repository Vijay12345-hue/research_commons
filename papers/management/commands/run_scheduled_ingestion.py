import time

from django.core.management.base import BaseCommand

from institutional_analytics.warehouse import build_star_schema_warehouse
from papers.ingestion_service import run_full_external_ingestion
from recommendations.services import compute_association_rules, compute_member_communities
from trends.services import run_anomaly_detection, run_trend_and_spike_detection


class Command(BaseCommand):
    help = (
        "Lightweight Python scheduler for periodic incremental batch ingestion (F4), "
        "recommendation mining (F6), trend/anomaly detection (F7), and warehouse refresh (F9)."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--interval-minutes",
            type=int,
            default=60,
            help="Polling interval in minutes between incremental runs (default: 60).",
        )
        parser.add_argument(
            "--once",
            action="store_true",
            help="Execute a single incremental refresh cycle and exit (suitable for cron/Task Scheduler).",
        )

    def _run_cycle(self):
        self.stdout.write(self.style.NOTICE("Running incremental ELT + mining cycle..."))
        ing = run_full_external_ingestion(per_openalex_topic=20, per_arxiv_topic=10, incremental=True)
        self.stdout.write(f"  [F4] Total canonical external papers: {ing['total_papers']}")

        rules = compute_association_rules()
        comms = compute_member_communities()
        self.stdout.write(f"  [F6] Mined {rules['rules_count']} FP-Growth rules, {comms['communities_count']} communities")

        trends = run_trend_and_spike_detection()
        anoms = run_anomaly_detection()
        self.stdout.write(f"  [F7] Trends computed ({trends['spikes_detected']} spikes), {anoms['flags_created']} anomaly flags")

        wh = build_star_schema_warehouse()
        self.stdout.write(f"  [F9] Star-schema Parquet warehouse refreshed ({len(wh['tables_written'])} tables)")
        self.stdout.write(self.style.SUCCESS("Scheduled cycle complete."))

    def handle(self, *args, **options):
        if options["once"]:
            self._run_cycle()
            return

        interval_sec = max(60, options["interval_minutes"] * 60)
        self.stdout.write(self.style.NOTICE(f"Scheduler started (interval={options['interval_minutes']} min). Ctrl+C to stop."))
        while True:
            self._run_cycle()
            time.sleep(interval_sec)
