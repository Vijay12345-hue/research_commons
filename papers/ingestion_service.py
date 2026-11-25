import hashlib
import json
import logging
import re
from datetime import date, datetime
from io import BytesIO
from urllib.parse import urlencode
from xml.etree import ElementTree

import feedparser
import requests
from django.conf import settings
from django.utils import timezone

from accounts.models import Topic
from research_library.object_storage import get_minio_client
from unified_search.embedding_service import get_embedding_model

from .citation_graph import resolve_citations_and_compute_pagerank
from .deduplication import (
    PaperDeduplicator,
    normalize_arxiv_id,
    normalize_author_name,
    normalize_doi,
    normalize_title,
)
from .models import DuplicateCandidateLink, ExternalPaper, PaperCitation, RawIngestionBatch

logger = logging.getLogger(__name__)

# Domain queries aligned with Chanakya University's 6 Schools & Departments
OPENALEX_TOPIC_QUERIES = [
    ("Machine Learning", "machine learning neural networks deep learning"),
    ("Artificial Intelligence", "artificial intelligence large language models reasoning"),
    ("Data Science", "data mining data warehousing big data analytics"),
    ("Cybersecurity", "cybersecurity intrusion detection cryptography network security"),
    ("Internet of Things", "internet of things edge computing smart sensors"),
    ("Robotics", "autonomous robotics motion planning computer vision"),
    ("Renewable Energy", "renewable energy solar photovoltaic smart grid optimization"),
    ("Signal Processing", "signal processing biomedical EEG image reconstruction"),
    ("Biotechnology", "bioinformatics genomics CRISPR computational biology"),
    ("Economics & Public Policy", "digital economy public policy sustainable development governance"),
    ("Management & Finance", "supply chain analytics fintech corporate governance"),
    ("Quantum & Applied Math", "quantum computing optimization graph theory algorithms"),
]

ARXIV_QUERIES = [
    ("Machine Learning", "cat:cs.LG AND (transformer OR graph neural network)"),
    ("Artificial Intelligence", "cat:cs.AI AND (retrieval augmented generation OR reasoning)"),
    ("Data Science", "cat:cs.DB OR (cat:cs.IR AND semantic search)"),
    ("Cybersecurity", "cat:cs.CR AND (anomaly detection OR privacy)"),
    ("Robotics", "cat:cs.RO AND (autonomous OR manipulation)"),
    ("Biotechnology", "cat:q-bio.QM OR cat:q-bio.GN"),
]

CURATED_RSS_FEEDS = [
    ("MIT News - AI", "https://news.mit.edu/topic/mitartificial-intelligence2-rss.xml", "Artificial Intelligence"),
    ("arXiv cs.LG Recent", "https://rss.arxiv.org/rss/cs.LG", "Machine Learning"),
    ("arXiv cs.DB Recent", "https://rss.arxiv.org/rss/cs.DB", "Data Science"),
    ("ScienceDaily - Computers & Math", "https://www.sciencedaily.com/rss/computers_math.xml", "Data Science"),
]


def _ensure_minio_bucket(client, bucket):
    try:
        if not client.bucket_exists(bucket):
            client.make_bucket(bucket)
    except Exception:
        logger.warning("Could not verify/create MinIO bucket %s", bucket)


def store_raw_payload_in_minio(source, slug, payload_bytes, content_type="application/json"):
    """
    Persist raw external API / RSS response unchanged into MinIO data lake (`raw/external/...`).
    """
    ts = timezone.now().strftime("%Y%m%dT%H%M%SZ")
    ext = "xml" if "xml" in content_type else "json"
    safe_slug = re.sub(r"[^a-z0-9_-]+", "_", slug.lower())[:50].strip("_") or "batch"
    object_key = f"raw/external/{source}/{ts}_{safe_slug}.{ext}"

    try:
        client = get_minio_client()
        bucket = settings.MINIO_BUCKET
        _ensure_minio_bucket(client, bucket)
        client.put_object(
            bucket_name=bucket,
            object_name=object_key,
            data=BytesIO(payload_bytes),
            length=len(payload_bytes),
            content_type=content_type,
        )
        return object_key
    except Exception as exc:
        logger.warning("MinIO raw upload skipped (%s): %s", object_key, exc)
        return f"local-fallback://{object_key}"


def reconstruct_openalex_abstract(inverted_index):
    """Reconstruct plain-text abstract from OpenAlex inverted index dict."""
    if not inverted_index or not isinstance(inverted_index, dict):
        return ""
    max_pos = 0
    for positions in inverted_index.values():
        if positions:
            max_pos = max(max_pos, max(positions))
    words = [""] * (max_pos + 1)
    for word, positions in inverted_index.items():
        for pos in positions:
            if 0 <= pos <= max_pos:
                words[pos] = word
    return " ".join(w for w in words if w).strip()


def _parse_date(date_str):
    if not date_str:
        return None
    for fmt in ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%SZ", "%a, %d %b %Y %H:%M:%S %Z", "%a, %d %b %Y %H:%M:%S %z"):
        try:
            return datetime.strptime(date_str[:25].strip(), fmt).date()
        except ValueError:
            continue
    match = re.search(r"(\d{4})-(\d{2})-(\d{2})", str(date_str))
    if match:
        try:
            return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        except ValueError:
            return None
    return None


def build_deduplicator_from_db():
    dedup = PaperDeduplicator(lsh_threshold=0.55)
    for p in ExternalPaper.objects.only("id", "title", "doi", "arxiv_id", "authors").iterator(chunk_size=1000):
        dedup.index_record(
            key=p.id,
            title=p.title,
            doi=p.doi,
            arxiv_id=p.arxiv_id,
            authors=p.authors,
        )
    return dedup


def _get_or_create_topic(topic_name):
    # Handle existing typo 'Artificial Intellegiencs' gracefully if present
    clean_name = topic_name.strip()
    existing = Topic.objects.filter(name__iexact=clean_name).first()
    if existing:
        return existing
    obj, _ = Topic.objects.get_or_create(
        name=clean_name,
        defaults={"description": f"Research area covering {clean_name} at Chanakya University."},
    )
    return obj


def _make_canonical_key(doi, arxiv_id, norm_title, source_id):
    if doi:
        return f"doi:{doi}"
    if arxiv_id:
        return f"arxiv:{arxiv_id}"
    digest = hashlib.sha1((norm_title or source_id or "paper").encode("utf-8")).hexdigest()[:20]
    return f"title:{digest}"


def upsert_paper_record(record, dedup, raw_minio_key="", topic_obj=None):
    """
    Transform a single external record through MinHash+LSH & exact-ID entity resolution:
    - If matched to an existing canonical paper: merge sources, enrich missing metadata, log DuplicateCandidateLink.
    - Otherwise: insert canonical ExternalPaper and index into `dedup`.
    Returns (paper, inserted_bool, merged_bool).
    """
    title = " ".join(str(record.get("title") or "").split())[:500]
    if not title:
        return None, False, False

    abstract = " ".join(str(record.get("abstract") or "").split())
    doi = normalize_doi(record.get("doi", ""))
    arxiv_id = normalize_arxiv_id(record.get("arxiv_id", ""))
    openalex_id = str(record.get("openalex_id") or "").strip()
    authors = [a.strip() for a in (record.get("authors") or []) if a and str(a).strip()][:15]
    norm_authors = [f"{ln}_{fi}" for ln, fi in (normalize_author_name(a) for a in authors) if ln]
    source_label = record.get("source_label", "OpenAlex")
    primary_source = record.get("primary_source", "openalex")
    external_id = record.get("external_id") or openalex_id or doi or arxiv_id or title[:60]

    matched_id, method, score = dedup.find_match(
        title=title,
        doi=doi,
        arxiv_id=arxiv_id,
        authors=authors,
    )

    if matched_id is not None:
        paper = ExternalPaper.objects.filter(pk=matched_id).first()
        if paper:
            sources = list(paper.sources or [])
            changed = False
            if source_label not in sources:
                sources.append(source_label)
                paper.sources = sources
                changed = True

            source_ids = dict(paper.source_ids or {})
            if source_ids.get(source_label) != external_id:
                source_ids[source_label] = external_id
                paper.source_ids = source_ids
                changed = True

            if not paper.abstract and abstract:
                paper.abstract = abstract
                changed = True
            if not paper.doi and doi:
                paper.doi = doi
                changed = True
            if not paper.arxiv_id and arxiv_id:
                paper.arxiv_id = arxiv_id
                changed = True
            if not paper.openalex_id and openalex_id:
                paper.openalex_id = openalex_id
                changed = True
            if (record.get("citation_count") or 0) > paper.citation_count:
                paper.citation_count = record["citation_count"]
                changed = True
            if not paper.authors and authors:
                paper.authors = authors
                paper.normalized_authors = norm_authors
                changed = True

            if changed:
                paper.save()
            if topic_obj:
                paper.topics.add(topic_obj)

            DuplicateCandidateLink.objects.create(
                canonical_paper=paper,
                merged_source=source_label,
                merged_external_id=str(external_id)[:255],
                merged_title=title[:500],
                method=method or "minhash_lsh",
                similarity_score=float(score),
            )
            return paper, False, True

    norm_t = normalize_title(title)
    canonical_key = _make_canonical_key(doi, arxiv_id, norm_t, external_id)
    if ExternalPaper.objects.filter(canonical_key=canonical_key).exists():
        canonical_key = f"{canonical_key}:{hashlib.sha1(title.encode()).hexdigest()[:6]}"

    pub_date = record.get("published_date")
    if isinstance(pub_date, str):
        pub_date = _parse_date(pub_date)
    pub_year = record.get("publication_year") or (pub_date.year if pub_date else None)

    paper = ExternalPaper.objects.create(
        canonical_key=canonical_key,
        title=title,
        normalized_title=norm_t[:500],
        abstract=abstract,
        authors=authors,
        normalized_authors=norm_authors,
        venue=str(record.get("venue") or "")[:300],
        published_date=pub_date,
        publication_year=pub_year,
        doi=doi[:255],
        arxiv_id=arxiv_id[:100],
        openalex_id=openalex_id[:120],
        url=str(record.get("url") or "")[:500],
        primary_source=primary_source,
        sources=[source_label],
        source_ids={source_label: str(external_id)},
        keywords=list(record.get("keywords") or [])[:10],
        citation_count=int(record.get("citation_count") or 0),
        raw_minio_key=raw_minio_key[:500],
    )
    if topic_obj:
        paper.topics.add(topic_obj)

    dedup.index_record(
        key=paper.id,
        title=paper.title,
        doi=paper.doi,
        arxiv_id=paper.arxiv_id,
        authors=paper.authors,
    )
    return paper, True, False


def ingest_openalex_batch(topic_name, query, per_page=50, incremental=True, dedup=None):
    """
    Fetch open-access papers with abstracts & referenced_works (citations) from OpenAlex API.
    Stores raw JSON response unchanged in MinIO, then transforms into ExternalPaper + PaperCitation.
    """
    dedup = dedup or build_deduplicator_from_db()
    topic_obj = _get_or_create_topic(topic_name)

    last_batch = None
    if incremental:
        last_batch = (
            RawIngestionBatch.objects.filter(
                source="openalex", query_or_feed=query, status="completed"
            )
            .order_by("-completed_at")
            .first()
        )

    batch = RawIngestionBatch.objects.create(
        source="openalex",
        query_or_feed=query,
        watermark_date=last_batch.watermark_date if last_batch else None,
        status="running",
    )

    filters = ["has_abstract:true"]
    if incremental and last_batch and last_batch.watermark_date:
        filters.append(f"from_publication_date:{last_batch.watermark_date.isoformat()}")
    else:
        filters.append("from_publication_date:2018-01-01")

    params = {
        "search": query,
        "filter": ",".join(filters),
        "per-page": min(per_page, 100),
        "sort": "cited_by_count:desc",
        "mailto": "research-commons@chanakyauniversity.edu.in",
    }
    url = "https://api.openalex.org/works?" + urlencode(params)

    try:
        resp = requests.get(
            url,
            headers={"User-Agent": "ChanakyaResearchCommons/1.0"},
            timeout=25,
        )
        resp.raise_for_status()
        raw_bytes = resp.content
        raw_key = store_raw_payload_in_minio("openalex", topic_name, raw_bytes, "application/json")
        data = resp.json()
        works = data.get("results", [])

        inserted = 0
        merged = 0
        latest_pub_date = last_batch.watermark_date if last_batch else None
        citation_edges_to_create = []

        for work in works:
            title = work.get("display_name") or work.get("title") or ""
            abstract = reconstruct_openalex_abstract(work.get("abstract_inverted_index"))
            if not title or len(abstract) < 40:
                continue

            oa_id = (work.get("id") or "").replace("https://openalex.org/", "")
            ids = work.get("ids") or {}
            doi = normalize_doi(work.get("doi") or ids.get("doi") or "")

            # Extract arXiv ID if OpenAlex links to arXiv
            arxiv_id = ""
            for loc in work.get("locations") or []:
                landing = (loc.get("landing_page_url") or "") + " " + (loc.get("pdf_url") or "")
                m = re.search(r"arxiv\.org/(?:abs|pdf)/([0-9]{4}\.[0-9]{4,5})", landing)
                if m:
                    arxiv_id = normalize_arxiv_id(m.group(1))
                    break

            authors = []
            for auth in (work.get("authorships") or [])[:12]:
                name = (auth.get("author") or {}).get("display_name")
                if name:
                    authors.append(name)

            primary_loc = work.get("primary_location") or {}
            source_info = primary_loc.get("source") or {}
            venue = source_info.get("display_name") or ""
            landing_url = primary_loc.get("landing_page_url") or (f"https://doi.org/{doi}" if doi else work.get("id") or "")
            pub_date = _parse_date(work.get("publication_date"))
            if pub_date and (latest_pub_date is None or pub_date > latest_pub_date):
                latest_pub_date = pub_date

            keywords = [
                c.get("display_name")
                for c in (work.get("concepts") or [])[:6]
                if c.get("display_name")
            ]

            paper, was_inserted, was_merged = upsert_paper_record(
                {
                    "title": title,
                    "abstract": abstract,
                    "doi": doi,
                    "arxiv_id": arxiv_id,
                    "openalex_id": oa_id,
                    "authors": authors,
                    "venue": venue,
                    "published_date": pub_date,
                    "publication_year": work.get("publication_year"),
                    "url": landing_url,
                    "primary_source": "openalex",
                    "source_label": "OpenAlex",
                    "external_id": oa_id,
                    "keywords": keywords,
                    "citation_count": work.get("cited_by_count") or 0,
                },
                dedup=dedup,
                raw_minio_key=raw_key,
                topic_obj=topic_obj,
            )

            if was_inserted:
                inserted += 1
            elif was_merged:
                merged += 1

            if paper:
                for ref_url in (work.get("referenced_works") or [])[:25]:
                    ref_id = str(ref_url).replace("https://openalex.org/", "").strip()
                    if ref_id and ref_id != oa_id:
                        citation_edges_to_create.append(
                            PaperCitation(citing_paper=paper, cited_external_id=ref_id[:120])
                        )

        if citation_edges_to_create:
            PaperCitation.objects.bulk_create(citation_edges_to_create, ignore_conflicts=True, batch_size=500)

        batch.raw_minio_key = raw_key
        batch.records_fetched = len(works)
        batch.records_inserted = inserted
        batch.records_merged = merged
        batch.watermark_date = latest_pub_date or timezone.now().date()
        batch.status = "completed"
        batch.completed_at = timezone.now()
        batch.save()
        return batch

    except Exception as exc:
        batch.status = "failed"
        batch.error_message = str(exc)[:2000]
        batch.completed_at = timezone.now()
        batch.save()
        logger.warning("OpenAlex batch failed for %s: %s", topic_name, exc)
        return batch


def ingest_arxiv_batch(topic_name, search_query, max_results=25, dedup=None):
    """
    Fetch recent papers from arXiv Atom API, store raw XML unchanged in MinIO,
    and deduplicate against existing OpenAlex / arXiv records.
    """
    dedup = dedup or build_deduplicator_from_db()
    topic_obj = _get_or_create_topic(topic_name)

    batch = RawIngestionBatch.objects.create(
        source="arxiv",
        query_or_feed=search_query,
        status="running",
    )

    url = "https://export.arxiv.org/api/query?" + urlencode(
        {
            "search_query": search_query,
            "start": 0,
            "max_results": max_results,
            "sortBy": "relevance",
            "sortOrder": "descending",
        }
    )

    try:
        resp = requests.get(url, headers={"User-Agent": "ChanakyaResearchCommons/1.0"}, timeout=25)
        resp.raise_for_status()
        raw_bytes = resp.content
        raw_key = store_raw_payload_in_minio("arxiv", topic_name, raw_bytes, "application/xml")

        root = ElementTree.fromstring(raw_bytes)
        ns = {
            "atom": "http://www.w3.org/2005/Atom",
            "arxiv": "http://arxiv.org/schemas/atom",
        }
        entries = root.findall("atom:entry", ns)

        inserted = 0
        merged = 0
        for entry in entries:
            paper_url = entry.findtext("atom:id", default="", namespaces=ns)
            arxiv_id = normalize_arxiv_id(paper_url)
            title = " ".join((entry.findtext("atom:title", default="", namespaces=ns)).split())
            abstract = " ".join((entry.findtext("atom:summary", default="", namespaces=ns)).split())
            if not title or not abstract:
                continue

            authors = [
                a.findtext("atom:name", default="", namespaces=ns).strip()
                for a in entry.findall("atom:author", ns)
            ]
            doi = normalize_doi(entry.findtext("arxiv:doi", default="", namespaces=ns))
            pub_date = _parse_date(entry.findtext("atom:published", default="", namespaces=ns))

            _, was_inserted, was_merged = upsert_paper_record(
                {
                    "title": title,
                    "abstract": abstract,
                    "doi": doi,
                    "arxiv_id": arxiv_id,
                    "authors": authors,
                    "venue": "arXiv Preprint",
                    "published_date": pub_date,
                    "publication_year": pub_date.year if pub_date else None,
                    "url": f"https://arxiv.org/abs/{arxiv_id}" if arxiv_id else paper_url,
                    "primary_source": "arxiv",
                    "source_label": "arXiv",
                    "external_id": arxiv_id or paper_url,
                    "keywords": [topic_name],
                    "citation_count": 0,
                },
                dedup=dedup,
                raw_minio_key=raw_key,
                topic_obj=topic_obj,
            )
            if was_inserted:
                inserted += 1
            elif was_merged:
                merged += 1

        batch.raw_minio_key = raw_key
        batch.records_fetched = len(entries)
        batch.records_inserted = inserted
        batch.records_merged = merged
        batch.watermark_date = timezone.now().date()
        batch.status = "completed"
        batch.completed_at = timezone.now()
        batch.save()
        return batch

    except Exception as exc:
        batch.status = "failed"
        batch.error_message = str(exc)[:2000]
        batch.completed_at = timezone.now()
        batch.save()
        logger.warning("arXiv batch failed for %s: %s", topic_name, exc)
        return batch


def ingest_rss_feed(feed_name, feed_url, topic_name, max_items=20, dedup=None):
    """
    Fetch research news & technical articles from a curated open RSS feed,
    store raw XML in MinIO, and transform into ExternalPaper records.
    """
    dedup = dedup or build_deduplicator_from_db()
    topic_obj = _get_or_create_topic(topic_name)

    batch = RawIngestionBatch.objects.create(
        source="rss",
        query_or_feed=f"{feed_name} ({feed_url})",
        status="running",
    )

    try:
        resp = requests.get(feed_url, headers={"User-Agent": "ChanakyaResearchCommons/1.0"}, timeout=20)
        resp.raise_for_status()
        raw_bytes = resp.content
        raw_key = store_raw_payload_in_minio("rss", feed_name, raw_bytes, "application/xml")

        parsed = feedparser.parse(raw_bytes)
        entries = (parsed.entries or [])[:max_items]

        inserted = 0
        merged = 0
        for entry in entries:
            title = " ".join(str(entry.get("title") or "").split())
            summary = re.sub(r"<[^>]+>", " ", str(entry.get("summary") or entry.get("description") or ""))
            summary = " ".join(summary.split())
            link = str(entry.get("link") or "")
            if not title or len(summary) < 25:
                continue

            arxiv_id = normalize_arxiv_id(link) if "arxiv.org" in link else ""
            authors = []
            if entry.get("author"):
                authors = [a.strip() for a in str(entry.get("author")).split(",") if a.strip()]
            pub_date = _parse_date(entry.get("published") or entry.get("updated"))

            _, was_inserted, was_merged = upsert_paper_record(
                {
                    "title": title,
                    "abstract": summary[:2500],
                    "arxiv_id": arxiv_id,
                    "authors": authors,
                    "venue": feed_name,
                    "published_date": pub_date,
                    "publication_year": pub_date.year if pub_date else timezone.now().year,
                    "url": link,
                    "primary_source": "rss",
                    "source_label": f"RSS: {feed_name}",
                    "external_id": link or title[:80],
                    "keywords": [topic_name, "Research Feed"],
                    "citation_count": 0,
                },
                dedup=dedup,
                raw_minio_key=raw_key,
                topic_obj=topic_obj,
            )
            if was_inserted:
                inserted += 1
            elif was_merged:
                merged += 1

        batch.raw_minio_key = raw_key
        batch.records_fetched = len(entries)
        batch.records_inserted = inserted
        batch.records_merged = merged
        batch.watermark_date = timezone.now().date()
        batch.status = "completed"
        batch.completed_at = timezone.now()
        batch.save()
        return batch

    except Exception as exc:
        batch.status = "failed"
        batch.error_message = str(exc)[:2000]
        batch.completed_at = timezone.now()
        batch.save()
        logger.warning("RSS feed failed for %s: %s", feed_name, exc)
        return batch


def batch_generate_external_paper_embeddings(batch_size=64):
    """
    Efficiently generate 384-dim embeddings (all-MiniLM-L6-v2) for all ExternalPaper
    rows that do not yet have an embedding.
    """
    missing = list(
        ExternalPaper.objects.filter(embedding__isnull=True).only("id", "title", "abstract", "venue", "keywords")
    )
    if not missing:
        return 0

    model = get_embedding_model()
    texts = [
        f"{p.title}. {p.abstract[:1000]} {' '.join(p.keywords or [])}".strip()
        for p in missing
    ]

    vectors = model.encode(texts, batch_size=batch_size, normalize_embeddings=True, show_progress_bar=False)
    for paper, vec in zip(missing, vectors):
        paper.embedding = vec.tolist()

    ExternalPaper.objects.bulk_update(missing, ["embedding"], batch_size=200)
    return len(missing)


def run_full_external_ingestion(per_openalex_topic=50, per_arxiv_topic=20, incremental=True):
    """
    Orchestrates full ELT pipeline: OpenAlex + arXiv + Curated RSS -> MinIO raw ->
    MinHash+LSH deduplication -> PostgreSQL -> Batch embeddings -> Citation Graph PageRank.
    """
    dedup = build_deduplicator_from_db()
    summary = {"openalex": [], "arxiv": [], "rss": []}

    for topic_name, query in OPENALEX_TOPIC_QUERIES:
        b = ingest_openalex_batch(
            topic_name=topic_name,
            query=query,
            per_page=per_openalex_topic,
            incremental=incremental,
            dedup=dedup,
        )
        summary["openalex"].append(
            {"topic": topic_name, "fetched": b.records_fetched, "inserted": b.records_inserted, "merged": b.records_merged, "status": b.status}
        )

    for topic_name, query in ARXIV_QUERIES:
        b = ingest_arxiv_batch(
            topic_name=topic_name,
            search_query=query,
            max_results=per_arxiv_topic,
            dedup=dedup,
        )
        summary["arxiv"].append(
            {"topic": topic_name, "fetched": b.records_fetched, "inserted": b.records_inserted, "merged": b.records_merged, "status": b.status}
        )

    for feed_name, feed_url, topic_name in CURATED_RSS_FEEDS:
        b = ingest_rss_feed(
            feed_name=feed_name,
            feed_url=feed_url,
            topic_name=topic_name,
            max_items=15,
            dedup=dedup,
        )
        summary["rss"].append(
            {"feed": feed_name, "fetched": b.records_fetched, "inserted": b.records_inserted, "merged": b.records_merged, "status": b.status}
        )

    embedded_count = batch_generate_external_paper_embeddings()
    graph_stats = resolve_citations_and_compute_pagerank()
    summary["embedded"] = embedded_count
    summary["citation_graph"] = graph_stats
    summary["total_papers"] = ExternalPaper.objects.count()
    return summary
