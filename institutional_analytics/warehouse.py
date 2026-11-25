import io
import logging
from collections import defaultdict
from pathlib import Path

import numpy as np
import pandas as pd
from django.conf import settings
from django.contrib.auth import get_user_model
from django.utils import timezone
from scipy.cluster.hierarchy import fcluster, linkage

from accounts.models import Department, MemberFollow, Profile, Topic
from discussions.models import Comment, DiscussionPost, PostVote
from papers.models import ExternalPaper
from research_library.models import ResearchResource, SavedResearchItem
from research_library.object_storage import get_minio_client
from trends.models import ActivityEvent
from unified_search.embedding_service import get_embedding_model

from .models import TopicCluster, WarehouseRefreshLog

logger = logging.getLogger(__name__)
User = get_user_model()


def compute_hierarchical_topic_clusters(max_clusters=5):
    """
    Runs Ward hierarchical agglomerative clustering over 384-dim sentence-transformer
    embeddings of Chanakya University research topics.
    """
    topics = list(Topic.objects.all().order_by("id"))
    if not topics:
        return {}

    if len(topics) <= 2:
        TopicCluster.objects.all().delete()
        mapping = {}
        for idx, t in enumerate(topics, start=1):
            label = t.name
            TopicCluster.objects.create(topic=t, cluster_id=idx, cluster_label=label, parent_distance=0.0)
            mapping[t.id] = (idx, label)
        return mapping

    model = get_embedding_model()
    texts = [f"{t.name}. {t.description or ''}".strip() for t in topics]
    embs = model.encode(texts, normalize_embeddings=True, show_progress_bar=False)

    Z = linkage(embs, method="ward")
    n_clusters = min(max_clusters, max(2, len(topics) // 3))
    labels = fcluster(Z, t=n_clusters, criterion="maxclust")

    # Group topics per cluster and assign readable domain label
    cluster_members = defaultdict(list)
    for topic, cid in zip(topics, labels):
        cluster_members[int(cid)].append(topic)

    # Approximate merge distance per cluster
    avg_dist = float(np.mean(Z[:, 2])) if len(Z) else 0.0

    TopicCluster.objects.all().delete()
    mapping = {}
    rows = []
    for cid, member_topics in sorted(cluster_members.items()):
        top_names = [t.name for t in member_topics[:2]]
        label = " / ".join(top_names) + (f" (+{len(member_topics) - 2})" if len(member_topics) > 2 else "")
        for t in member_topics:
            rows.append(
                TopicCluster(
                    topic=t,
                    cluster_id=cid,
                    cluster_label=label[:150],
                    parent_distance=round(avg_dist, 4),
                )
            )
            mapping[t.id] = (cid, label[:150])

    TopicCluster.objects.bulk_create(rows)
    return mapping


def _write_parquet_and_sync_minio(df, filename, warehouse_dir, minio_client=None, bucket=None):
    warehouse_dir.mkdir(parents=True, exist_ok=True)
    local_path = warehouse_dir / filename
    df.to_parquet(local_path, index=False, engine="pyarrow")

    synced = False
    if minio_client and bucket:
        try:
            buf = io.BytesIO()
            df.to_parquet(buf, index=False, engine="pyarrow")
            data = buf.getvalue()
            minio_client.put_object(
                bucket_name=bucket,
                object_name=f"warehouse/{filename}",
                data=io.BytesIO(data),
                length=len(data),
                content_type="application/octet-stream",
            )
            synced = True
        except Exception as exc:
            logger.warning("MinIO Parquet sync skipped for %s: %s", filename, exc)
    return synced


def build_star_schema_warehouse():
    """
    ETL job exporting operational PostgreSQL data into a dimensional Star Schema
    stored as columnar Parquet files (local `warehouse/` + MinIO `warehouse/`),
    ready for DuckDB OLAP queries in F9.

    Star Schema Tables:
      - dim_date.parquet
      - dim_department.parquet
      - dim_member.parquet
      - dim_topic.parquet (enriched with Ward hierarchical clusters)
      - dim_resource.parquet
      - fact_activity.parquet
      - fact_collaboration.parquet
    """
    log = WarehouseRefreshLog.objects.create(status="running")
    warehouse_dir = Path(getattr(settings, "WAREHOUSE_DIR", settings.BASE_DIR / "warehouse"))

    try:
        cluster_map = compute_hierarchical_topic_clusters(max_clusters=5)

        minio_client = None
        bucket = settings.MINIO_BUCKET
        try:
            minio_client = get_minio_client()
            if not minio_client.bucket_exists(bucket):
                minio_client.make_bucket(bucket)
        except Exception:
            minio_client = None

        # 1. dim_department
        dept_rows = []
        for d in Department.objects.select_related("school").all():
            dept_rows.append(
                {
                    "department_id": int(d.id),
                    "department_name": d.name,
                    "department_code": d.code,
                    "school_name": d.school.name if d.school else "Unassigned",
                }
            )
        dim_department = pd.DataFrame(
            dept_rows or [{"department_id": 0, "department_name": "Unassigned", "department_code": "NONE", "school_name": "Unassigned"}]
        )

        # 2. dim_member
        user_dept_map = {}
        member_rows = []
        for p in Profile.objects.select_related("user", "department", "department__school").all():
            did = int(p.department_id) if p.department_id else 0
            user_dept_map[p.user_id] = did
            member_rows.append(
                {
                    "user_id": int(p.user_id),
                    "username": p.user.username,
                    "full_name": p.user.get_full_name() or p.user.username,
                    "role": p.role,
                    "department_id": did,
                    "department_name": p.department.name if p.department else "Unassigned",
                    "school_name": (
                        p.department.school.name
                        if (p.department and p.department.school)
                        else "Unassigned"
                    ),
                }
            )
        dim_member = pd.DataFrame(
            member_rows or [{"user_id": 0, "username": "none", "full_name": "None", "role": "student", "department_id": 0, "department_name": "Unassigned", "school_name": "Unassigned"}]
        )

        # 3. dim_topic
        topic_rows = []
        for t in Topic.objects.all():
            cid, clabel = cluster_map.get(t.id, (0, "General"))
            topic_rows.append(
                {
                    "topic_id": int(t.id),
                    "topic_name": t.name,
                    "cluster_id": int(cid),
                    "cluster_label": clabel,
                }
            )
        dim_topic = pd.DataFrame(
            topic_rows or [{"topic_id": 0, "topic_name": "General", "cluster_id": 0, "cluster_label": "General"}]
        )

        # 4. dim_resource (Chanakya Library items enriched with ExternalPaper PageRank/citations)
        ext_by_res = {
            ep.library_resource_id: ep
            for ep in ExternalPaper.objects.filter(library_resource__isnull=False)
        }
        save_counts = dict(
            SavedResearchItem.objects.values_list("resource_id").annotate(c=pd.NamedAgg if False else None)
            if False
            else []
        )
        # Count saves & post attachments efficiently
        save_cnt_map = defaultdict(int)
        for rid in SavedResearchItem.objects.values_list("resource_id", flat=True):
            save_cnt_map[rid] += 1

        discuss_cnt_map = defaultdict(int)
        for rid in DiscussionPost.resources.through.objects.values_list("researchresource_id", flat=True):
            discuss_cnt_map[rid] += 1

        res_rows = []
        for r in ResearchResource.objects.all():
            ep = ext_by_res.get(r.id)
            res_rows.append(
                {
                    "resource_id": int(r.id),
                    "title": r.title,
                    "resource_type": r.resource_type,
                    "primary_source": ep.primary_source if ep else "library",
                    "pagerank_score": float(ep.pagerank_score) if ep else 0.0,
                    "citation_count": int(ep.citation_count) if ep else 0,
                    "save_count": int(save_cnt_map.get(r.id, 0)),
                    "discussion_count": int(discuss_cnt_map.get(r.id, 0)),
                }
            )
        dim_resource = pd.DataFrame(
            res_rows or [{
                "resource_id": 0, "title": "None", "resource_type": "link",
                "primary_source": "library", "pagerank_score": 0.0,
                "citation_count": 0, "save_count": 0, "discussion_count": 0,
            }]
        )

        # 5. fact_activity
        weight_map = {
            "view": 1.0,
            "search": 1.0,
            "save": 3.0,
            "upvote": 1.5,
            "comment": 2.5,
            "post": 4.0,
            "follow": 2.0,
            "assistant_query": 2.0,
        }
        act_rows = []
        date_set = set()
        for ev in ActivityEvent.objects.values(
            "id", "user_id", "event_type", "topic_id", "resource_id", "created_at"
        ).iterator(chunk_size=5000):
            dt = ev["created_at"].date()
            date_key = int(dt.strftime("%Y%m%d"))
            date_set.add(dt)
            act_rows.append(
                {
                    "event_id": int(ev["id"]),
                    "date_key": date_key,
                    "full_date": dt.isoformat(),
                    "year_month": dt.strftime("%Y-%m"),
                    "week_label": dt.strftime("%Y-W%W"),
                    "user_id": int(ev["user_id"]),
                    "department_id": int(user_dept_map.get(ev["user_id"], 0)),
                    "topic_id": int(ev["topic_id"] or 0),
                    "resource_id": int(ev["resource_id"] or 0),
                    "event_type": ev["event_type"],
                    "weight": float(weight_map.get(ev["event_type"], 1.0)),
                }
            )
        fact_activity = pd.DataFrame(
            act_rows or [{
                "event_id": 0, "date_key": int(timezone.now().strftime("%Y%m%d")),
                "full_date": timezone.now().date().isoformat(),
                "year_month": timezone.now().strftime("%Y-%m"),
                "week_label": timezone.now().strftime("%Y-W%W"),
                "user_id": 0, "department_id": 0, "topic_id": 0,
                "resource_id": 0, "event_type": "view", "weight": 0.0,
            }]
        )

        # 6. fact_collaboration (follows + comment-on-post + co-saved resources)
        collab_rows = []
        for f_uid, t_uid, ts in MemberFollow.objects.values_list("follower_id", "followed_id", "created_at"):
            dt = ts.date()
            date_set.add(dt)
            collab_rows.append(
                {
                    "source_user_id": int(f_uid),
                    "target_user_id": int(t_uid),
                    "source_dept_id": int(user_dept_map.get(f_uid, 0)),
                    "target_dept_id": int(user_dept_map.get(t_uid, 0)),
                    "interaction_type": "follow",
                    "date_key": int(dt.strftime("%Y%m%d")),
                    "weight": 2.0,
                }
            )

        for c_uid, p_uid, ts in Comment.objects.values_list("author_id", "post__author_id", "created_at").iterator(chunk_size=3000):
            if c_uid == p_uid:
                continue
            dt = ts.date()
            date_set.add(dt)
            collab_rows.append(
                {
                    "source_user_id": int(c_uid),
                    "target_user_id": int(p_uid),
                    "source_dept_id": int(user_dept_map.get(c_uid, 0)),
                    "target_dept_id": int(user_dept_map.get(p_uid, 0)),
                    "interaction_type": "discussion_comment",
                    "date_key": int(dt.strftime("%Y%m%d")),
                    "weight": 3.0,
                }
            )

        for v_uid, p_uid, ts in PostVote.objects.values_list("user_id", "post__author_id", "created_at").iterator(chunk_size=3000):
            if v_uid == p_uid:
                continue
            dt = ts.date()
            date_set.add(dt)
            collab_rows.append(
                {
                    "source_user_id": int(v_uid),
                    "target_user_id": int(p_uid),
                    "source_dept_id": int(user_dept_map.get(v_uid, 0)),
                    "target_dept_id": int(user_dept_map.get(p_uid, 0)),
                    "interaction_type": "upvote",
                    "date_key": int(dt.strftime("%Y%m%d")),
                    "weight": 1.0,
                }
            )

        fact_collaboration = pd.DataFrame(
            collab_rows or [{
                "source_user_id": 0, "target_user_id": 0,
                "source_dept_id": 0, "target_dept_id": 0,
                "interaction_type": "follow",
                "date_key": int(timezone.now().strftime("%Y%m%d")),
                "weight": 0.0,
            }]
        )

        # 7. dim_date
        if not date_set:
            date_set.add(timezone.now().date())
        date_rows = []
        for dt in sorted(date_set):
            date_rows.append(
                {
                    "date_key": int(dt.strftime("%Y%m%d")),
                    "full_date": dt.isoformat(),
                    "year": dt.year,
                    "quarter": (dt.month - 1) // 3 + 1,
                    "month": dt.month,
                    "month_name": dt.strftime("%b %Y"),
                    "year_month": dt.strftime("%Y-%m"),
                    "week_of_year": int(dt.strftime("%W")),
                    "day_of_week": dt.strftime("%A"),
                }
            )
        dim_date = pd.DataFrame(date_rows)

        tables = {
            "dim_date.parquet": dim_date,
            "dim_department.parquet": dim_department,
            "dim_member.parquet": dim_member,
            "dim_topic.parquet": dim_topic,
            "dim_resource.parquet": dim_resource,
            "fact_activity.parquet": fact_activity,
            "fact_collaboration.parquet": fact_collaboration,
        }

        row_counts = {}
        minio_synced_all = True
        for fname, df in tables.items():
            ok = _write_parquet_and_sync_minio(df, fname, warehouse_dir, minio_client, bucket)
            minio_synced_all = minio_synced_all and ok
            row_counts[fname] = int(len(df))

        log.status = "completed"
        log.completed_at = timezone.now()
        log.tables_written = list(tables.keys())
        log.row_counts = row_counts
        log.minio_synced = minio_synced_all
        log.save()

        return {
            "status": "completed",
            "warehouse_dir": str(warehouse_dir),
            "tables_written": log.tables_written,
            "row_counts": row_counts,
            "minio_synced": minio_synced_all,
        }

    except Exception as exc:
        log.status = "failed"
        log.error_message = str(exc)[:2000]
        log.completed_at = timezone.now()
        log.save()
        raise
