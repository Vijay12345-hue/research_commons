from pathlib import Path

import duckdb
from django.conf import settings

from .warehouse import build_star_schema_warehouse


def _warehouse_path(filename):
    wdir = Path(getattr(settings, "WAREHOUSE_DIR", settings.BASE_DIR / "warehouse"))
    return str((wdir / filename).resolve()).replace("\\", "/")


def ensure_warehouse_ready():
    wdir = Path(getattr(settings, "WAREHOUSE_DIR", settings.BASE_DIR / "warehouse"))
    required = [
        "dim_date.parquet",
        "dim_department.parquet",
        "dim_member.parquet",
        "dim_topic.parquet",
        "dim_resource.parquet",
        "fact_activity.parquet",
        "fact_collaboration.parquet",
    ]
    if not all((wdir / f).exists() for f in required):
        build_star_schema_warehouse()


def _connect_with_views():
    ensure_warehouse_ready()
    con = duckdb.connect(":memory:")
    for table in (
        "dim_date",
        "dim_department",
        "dim_member",
        "dim_topic",
        "dim_resource",
        "fact_activity",
        "fact_collaboration",
    ):
        path = _warehouse_path(f"{table}.parquet")
        con.execute(f"CREATE VIEW {table} AS SELECT * FROM read_parquet('{path}')")
    return con


def run_institutional_olap_queries(department_id=None, topic_id=None, member_id=None):
    """
    Executes DuckDB analytical SQL queries directly over the Parquet Star Schema:
      1. Executive KPIs
      2. Topics by department over time
      3. Cross-department collaboration matrix
      4. Most saved & most discussed papers + weekly engagement trends
      5. 4-Level Hierarchical Drill-Down: University -> Department -> Topic -> Member
      6. Ward Hierarchical Topic Clusters
    """
    con = _connect_with_views()
    try:
        # 1. KPIs
        kpi_row = con.execute(
            """
            SELECT
                (SELECT COUNT(*) FROM fact_activity WHERE event_id > 0) AS total_events,
                (SELECT COUNT(DISTINCT user_id) FROM fact_activity WHERE user_id > 0) AS active_members,
                (SELECT COUNT(DISTINCT department_id) FROM dim_member WHERE department_id > 0) AS active_departments,
                (SELECT COUNT(*) FROM dim_topic WHERE topic_id > 0) AS total_topics,
                (SELECT COUNT(*) FROM dim_resource WHERE resource_id > 0) AS library_papers,
                (SELECT COUNT(*) FROM fact_collaboration WHERE source_dept_id > 0 AND target_dept_id > 0 AND source_dept_id <> target_dept_id) AS cross_dept_interactions,
                (SELECT COUNT(*) FROM fact_collaboration WHERE source_dept_id > 0 AND target_dept_id > 0) AS total_interactions
            """
        ).fetchone()

        total_inter = kpi_row[6] or 1
        kpis = {
            "total_events": int(kpi_row[0]),
            "active_members": int(kpi_row[1]),
            "active_departments": int(kpi_row[2]),
            "total_topics": int(kpi_row[3]),
            "library_papers": int(kpi_row[4]),
            "cross_dept_interactions": int(kpi_row[5]),
            "cross_dept_pct": round((kpi_row[5] / total_inter) * 100.0, 1) if kpi_row[6] else 0.0,
        }

        # 2. Monthly engagement trends by event type
        eng_rows = con.execute(
            """
            SELECT
                year_month,
                SUM(CASE WHEN event_type IN ('view', 'search') THEN 1 ELSE 0 END) AS discovery_events,
                SUM(CASE WHEN event_type = 'save' THEN 1 ELSE 0 END) AS save_events,
                SUM(CASE WHEN event_type IN ('post', 'comment', 'upvote') THEN 1 ELSE 0 END) AS discussion_events,
                COUNT(*) AS total_events
            FROM fact_activity
            WHERE event_id > 0
            GROUP BY year_month
            ORDER BY year_month
            """
        ).fetchall()
        engagement_trends = {
            "labels": [r[0] for r in eng_rows],
            "discovery": [int(r[1]) for r in eng_rows],
            "saves": [int(r[2]) for r in eng_rows],
            "discussions": [int(r[3]) for r in eng_rows],
            "total": [int(r[4]) for r in eng_rows],
        }

        # 3. Research topics by department over time (top 6 departments x months)
        dept_time_rows = con.execute(
            """
            WITH top_depts AS (
                SELECT department_id
                FROM fact_activity
                WHERE department_id > 0
                GROUP BY department_id
                ORDER BY COUNT(*) DESC
                LIMIT 6
            )
            SELECT
                d.department_code,
                d.department_name,
                f.year_month,
                COUNT(*) AS cnt
            FROM fact_activity f
            JOIN dim_department d ON f.department_id = d.department_id
            WHERE f.department_id IN (SELECT department_id FROM top_depts)
            GROUP BY d.department_code, d.department_name, f.year_month
            ORDER BY f.year_month, d.department_code
            """
        ).fetchall()
        months = sorted({r[2] for r in dept_time_rows})
        dept_names = sorted({(r[0], r[1]) for r in dept_time_rows})
        dt_lookup = {(r[0], r[2]): int(r[3]) for r in dept_time_rows}
        dept_over_time = {
            "labels": months,
            "datasets": [
                {
                    "label": f"{code} ({name[:22]})",
                    "counts": [dt_lookup.get((code, m), 0) for m in months],
                }
                for code, name in dept_names
            ],
        }

        # 4. Top topics by department table
        dept_top_topics = con.execute(
            """
            SELECT
                d.department_id,
                d.department_name,
                d.school_name,
                t.topic_name,
                COUNT(*) AS events_count
            FROM fact_activity f
            JOIN dim_department d ON f.department_id = d.department_id
            JOIN dim_topic t ON f.topic_id = t.topic_id
            WHERE f.department_id > 0 AND f.topic_id > 0
            GROUP BY d.department_id, d.department_name, d.school_name, t.topic_name
            ORDER BY events_count DESC
            LIMIT 15
            """
        ).fetchall()

        # 5. Cross-department collaboration matrix
        collab_rows = con.execute(
            """
            SELECT
                d1.department_code AS src_code,
                d1.department_name AS src_name,
                d2.department_code AS dst_code,
                d2.department_name AS dst_name,
                COUNT(*) AS interactions,
                ROUND(SUM(c.weight), 1) AS total_weight
            FROM fact_collaboration c
            JOIN dim_department d1 ON c.source_dept_id = d1.department_id
            JOIN dim_department d2 ON c.target_dept_id = d2.department_id
            WHERE c.source_dept_id > 0 AND c.target_dept_id > 0
            GROUP BY d1.department_code, d1.department_name, d2.department_code, d2.department_name
            ORDER BY total_weight DESC
            """
        ).fetchall()

        cross_dept_pairs = [
            {
                "src_code": r[0],
                "src_name": r[1],
                "dst_code": r[2],
                "dst_name": r[3],
                "interactions": int(r[4]),
                "weight": float(r[5]),
                "is_cross": r[0] != r[2],
            }
            for r in collab_rows
            if r[0] != r[2]
        ][:12]

        # Build compact square matrix for top 8 departments
        active_dept_codes = [
            r[0]
            for r in con.execute(
                """
                SELECT d.department_code, COUNT(*) AS c
                FROM fact_activity f
                JOIN dim_department d ON f.department_id = d.department_id
                WHERE f.department_id > 0
                GROUP BY d.department_code
                ORDER BY c DESC
                LIMIT 8
                """
            ).fetchall()
        ]
        collab_lookup = {(r[0], r[2]): int(r[4]) for r in collab_rows}
        collab_matrix = {
            "codes": active_dept_codes,
            "rows": [
                {
                    "code": src,
                    "cells": [collab_lookup.get((src, dst), 0) for dst in active_dept_codes],
                }
                for src in active_dept_codes
            ],
        }

        # 6. Most saved & most discussed papers
        most_saved = [
            {
                "resource_id": int(r[0]),
                "title": r[1],
                "save_count": int(r[2]),
                "discussion_count": int(r[3]),
                "pagerank": round(float(r[4]), 3),
                "citations": int(r[5]),
            }
            for r in con.execute(
                """
                SELECT resource_id, title, save_count, discussion_count, pagerank_score, citation_count
                FROM dim_resource
                WHERE resource_id > 0
                ORDER BY save_count DESC, citation_count DESC
                LIMIT 10
                """
            ).fetchall()
        ]

        most_discussed = [
            {
                "resource_id": int(r[0]),
                "title": r[1],
                "discussion_count": int(r[2]),
                "save_count": int(r[3]),
            }
            for r in con.execute(
                """
                SELECT resource_id, title, discussion_count, save_count
                FROM dim_resource
                WHERE resource_id > 0 AND discussion_count > 0
                ORDER BY discussion_count DESC, save_count DESC
                LIMIT 10
                """
            ).fetchall()
        ]

        # 7. Hierarchical Topic Clusters
        cluster_rows = con.execute(
            """
            SELECT
                t.cluster_id,
                t.cluster_label,
                t.topic_id,
                t.topic_name,
                COUNT(f.event_id) AS events_count
            FROM dim_topic t
            LEFT JOIN fact_activity f ON t.topic_id = f.topic_id AND f.event_id > 0
            WHERE t.topic_id > 0
            GROUP BY t.cluster_id, t.cluster_label, t.topic_id, t.topic_name
            ORDER BY t.cluster_id, events_count DESC
            """
        ).fetchall()
        clusters = {}
        for cid, clabel, tid, tname, cnt in cluster_rows:
            entry = clusters.setdefault(int(cid), {"cluster_id": int(cid), "label": clabel, "topics": [], "total_events": 0})
            entry["topics"].append({"topic_id": int(tid), "name": tname, "events": int(cnt)})
            entry["total_events"] += int(cnt)
        topic_clusters = list(clusters.values())

        # 8. 4-LEVEL DRILL-DOWN: University -> Department -> Topic -> Member
        # Level 1: All departments at University level
        drill_departments = [
            {
                "department_id": int(r[0]),
                "department_name": r[1],
                "department_code": r[2],
                "school_name": r[3],
                "members_count": int(r[4]),
                "events_count": int(r[5]),
                "weighted_score": round(float(r[6]), 1),
            }
            for r in con.execute(
                """
                SELECT
                    d.department_id,
                    d.department_name,
                    d.department_code,
                    d.school_name,
                    COUNT(DISTINCT m.user_id) AS members_count,
                    COUNT(f.event_id) AS events_count,
                    COALESCE(SUM(f.weight), 0) AS weighted_score
                FROM dim_department d
                JOIN dim_member m ON d.department_id = m.department_id
                LEFT JOIN fact_activity f ON f.user_id = m.user_id AND f.event_id > 0
                WHERE d.department_id > 0
                GROUP BY d.department_id, d.department_name, d.department_code, d.school_name
                ORDER BY events_count DESC
                """
            ).fetchall()
        ]

        # Level 2: Topics within selected department (or university-wide if none selected)
        selected_dept = next((d for d in drill_departments if d["department_id"] == department_id), None)
        if department_id:
            drill_topics = [
                {"topic_id": int(r[0]), "topic_name": r[1], "cluster_label": r[2], "events_count": int(r[3]), "active_members": int(r[4])}
                for r in con.execute(
                    """
                    SELECT
                        t.topic_id,
                        t.topic_name,
                        t.cluster_label,
                        COUNT(f.event_id) AS events_count,
                        COUNT(DISTINCT f.user_id) AS active_members
                    FROM fact_activity f
                    JOIN dim_topic t ON f.topic_id = t.topic_id
                    WHERE f.department_id = ? AND f.topic_id > 0 AND f.event_id > 0
                    GROUP BY t.topic_id, t.topic_name, t.cluster_label
                    ORDER BY events_count DESC
                    """,
                    [int(department_id)],
                ).fetchall()
            ]
        else:
            drill_topics = [
                {"topic_id": int(r[0]), "topic_name": r[1], "cluster_label": r[2], "events_count": int(r[3]), "active_members": int(r[4])}
                for r in con.execute(
                    """
                    SELECT
                        t.topic_id,
                        t.topic_name,
                        t.cluster_label,
                        COUNT(f.event_id) AS events_count,
                        COUNT(DISTINCT f.user_id) AS active_members
                    FROM fact_activity f
                    JOIN dim_topic t ON f.topic_id = t.topic_id
                    WHERE f.topic_id > 0 AND f.event_id > 0
                    GROUP BY t.topic_id, t.topic_name, t.cluster_label
                    ORDER BY events_count DESC
                    """
                ).fetchall()
            ]

        selected_topic = next((t for t in drill_topics if t["topic_id"] == topic_id), None)

        # Level 3: Members within selected (department, topic)
        member_where = ["m.user_id > 0"]
        member_params = []
        if department_id:
            member_where.append("m.department_id = ?")
            member_params.append(int(department_id))
        if topic_id:
            member_where.append("f.topic_id = ?")
            member_params.append(int(topic_id))

        drill_members = [
            {
                "user_id": int(r[0]),
                "username": r[1],
                "full_name": r[2],
                "role": r[3],
                "department_name": r[4],
                "events_count": int(r[5]),
                "saves": int(r[6]),
                "posts_comments": int(r[7]),
            }
            for r in con.execute(
                f"""
                SELECT
                    m.user_id,
                    m.username,
                    m.full_name,
                    m.role,
                    m.department_name,
                    COUNT(f.event_id) AS events_count,
                    SUM(CASE WHEN f.event_type = 'save' THEN 1 ELSE 0 END) AS saves,
                    SUM(CASE WHEN f.event_type IN ('post', 'comment') THEN 1 ELSE 0 END) AS posts_comments
                FROM dim_member m
                JOIN fact_activity f ON m.user_id = f.user_id AND f.event_id > 0
                WHERE {' AND '.join(member_where)}
                GROUP BY m.user_id, m.username, m.full_name, m.role, m.department_name
                ORDER BY events_count DESC
                LIMIT 15
                """,
                member_params,
            ).fetchall()
        ]

        # Level 4: Member deep-dive
        selected_member = None
        if member_id:
            m_info = con.execute(
                "SELECT user_id, username, full_name, role, department_name, school_name FROM dim_member WHERE user_id = ?",
                [int(member_id)],
            ).fetchone()
            if m_info:
                breakdown = con.execute(
                    """
                    SELECT event_type, COUNT(*) AS c
                    FROM fact_activity
                    WHERE user_id = ? AND event_id > 0
                    GROUP BY event_type
                    ORDER BY c DESC
                    """,
                    [int(member_id)],
                ).fetchall()
                m_topics = con.execute(
                    """
                    SELECT t.topic_name, COUNT(*) AS c
                    FROM fact_activity f
                    JOIN dim_topic t ON f.topic_id = t.topic_id
                    WHERE f.user_id = ? AND f.topic_id > 0
                    GROUP BY t.topic_name
                    ORDER BY c DESC
                    LIMIT 6
                    """,
                    [int(member_id)],
                ).fetchall()
                selected_member = {
                    "user_id": int(m_info[0]),
                    "username": m_info[1],
                    "full_name": m_info[2],
                    "role": m_info[3],
                    "department_name": m_info[4],
                    "school_name": m_info[5],
                    "event_breakdown": [{"event_type": r[0], "count": int(r[1])} for r in breakdown],
                    "top_topics": [{"topic_name": r[0], "count": int(r[1])} for r in m_topics],
                }

        return {
            "kpis": kpis,
            "engagement_trends": engagement_trends,
            "dept_over_time": dept_over_time,
            "dept_top_topics": [
                {"department_id": int(r[0]), "department_name": r[1], "school_name": r[2], "topic_name": r[3], "events": int(r[4])}
                for r in dept_top_topics
            ],
            "cross_dept_pairs": cross_dept_pairs,
            "collab_matrix": collab_matrix,
            "most_saved": most_saved,
            "most_discussed": most_discussed,
            "topic_clusters": topic_clusters,
            "drill_departments": drill_departments,
            "drill_topics": drill_topics,
            "drill_members": drill_members,
            "selected_dept": selected_dept,
            "selected_topic": selected_topic,
            "selected_member": selected_member,
        }
    finally:
        con.close()
