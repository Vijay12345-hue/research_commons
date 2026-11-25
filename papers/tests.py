from django.test import TestCase

from papers.deduplication import (
    PaperDeduplicator,
    author_overlap_score,
    normalize_arxiv_id,
    normalize_doi,
    normalize_title,
)


class PaperDeduplicationTests(TestCase):
    def test_normalization_helpers(self):
        self.assertEqual(normalize_doi("https://doi.org/10.1145/12345.6789/"), "10.1145/12345.6789")
        self.assertEqual(normalize_arxiv_id("https://arxiv.org/abs/2305.12345v2"), "2305.12345")
        self.assertEqual(normalize_title("Attention Is All You Need!"), "attention is all you need")

    def test_author_entity_resolution(self):
        score = author_overlap_score(
            ["Ashish Vaswani", "Noam Shazeer"],
            ["Vaswani, A.", "N. Shazeer"],
        )
        self.assertEqual(score, 1.0)

    def test_minhash_lsh_near_duplicate_detection(self):
        dedup = PaperDeduplicator(lsh_threshold=0.50)
        dedup.index_record(
            key=1,
            title="Graph Neural Networks for Anomaly Detection in Cyber-Physical Systems",
            doi="10.1000/gnn-anom",
            authors=["Aarav Sharma", "Priya Nair"],
        )

        # Exact DOI match
        k, method, _ = dedup.find_match(
            title="Completely Formatted Differently",
            doi="https://doi.org/10.1000/gnn-anom",
        )
        self.assertEqual(k, 1)
        self.assertEqual(method, "exact_doi")

        # Near-duplicate without DOI + author variant
        k2, method2, sim2 = dedup.find_match(
            title="Graph Neural Networks for Anomaly Detection in Cyber Physical Systems",
            authors=["A. Sharma", "Nair, P."],
        )
        self.assertEqual(k2, 1)
        self.assertGreaterEqual(sim2, 0.8)

        # Distinct unrelated paper should not match
        k3, _, _ = dedup.find_match(
            title="Quantum Error Correction in Superconducting Qubit Lattices",
            authors=["John Doe"],
        )
        self.assertIsNone(k3)
