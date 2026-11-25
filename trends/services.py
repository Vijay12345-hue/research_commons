import hashlib
import math
from collections import Counter, defaultdict
from datetime import timedelta

import numpy as np
from django.contrib.auth import get_user_model
from django.db.models import Count
from django.utils import timezone
from sklearn.ensemble import IsolationForest
from sklearn.preprocessing import StandardScaler

from accounts.models import Profile, Topic
from discussions.models import Comment, DiscussionPost

from .models import ActivityEvent, AnomalyFlag, TopicTrendSnapshot

User = get_user_model()


# ==========================================
# 1. COUNT-MIN SKETCH (STREAM MINING SKETCH)
# ==========================================

class CountMinSketch:
    """
    Classic Count-Min Sketch (width w, depth d) for sub-linear frequency estimation
    of heavy-hitter topics and search queries over an activity event stream.
    """

    def __init__(self, width=256, depth=4):
        self.width = width
        self.depth = depth
        self.table = [[0] * width for _ in range(depth)]
        self.salts = [f"cms_salt_{i}_chanakya" for i in range(depth)]

    def _hash(self, item, row):
        digest = hashlib.blake2b(
            f"{self.salts[row]}:{item}".encode("utf-8"), digest_size=8
        ).digest()
        return int.from_bytes(digest, "big") % self.width

    def add(self, item, count=1):
        for r in range(self.depth):
            self.table[r][self._hash(item, r)] += count

    def query(self, item):
        return min(self.table[r][self._hash(item, r)] for r in range(self.depth))


# ==========================================
# 2. SLIDING WINDOW TREND & SPIKE DETECTION
# ==========================================

def run_trend_and_spike_detection(window_days=14, history_windows=10, reference_time=None, exclude_flagged_spam=True):
    """
    Stream-mining sliding window trend & spike detector:
      - Optionally excludes events from flagged high-severity spam/bot accounts so
        automated bursts do not trigger false organic topic spikes.
      - Computes exact counts + Count-Min Sketch estimates in the most recent `window_days` window.
      - Compares against `history_windows` prior non-overlapping baseline windows.
      - Flags a Topic Spike Alert when z_score >= 3.0 and current_count >= 15 and growth_rate >= 100%.
    """
    now = reference_time or timezone.now()
    current_start = now - timedelta(days=window_days)
    earliest_start = current_start - timedelta(days=window_days * history_windows)

    topics = list(Topic.objects.all())
    if not topics:
        return {"topics_evaluated": 0, "spikes_detected": 0, "avg_cms_rel_error": 0.0}

    flagged_spam_ids = set()
    if exclude_flagged_spam:
        flagged_spam_ids = set(
            AnomalyFlag.objects.filter(status="open", severity="high").values_list("user_id", flat=True)
        )

    # Stream all topic-tagged events over [earliest_start, now]
    events_qs = ActivityEvent.objects.filter(
        topic__isnull=False,
        created_at__gte=earliest_start,
        created_at__lte=now,
    )
    if flagged_spam_ids:
        events_qs = events_qs.exclude(user_id__in=flagged_spam_ids)
    events = list(events_qs.values_list("topic_id", "created_at"))

    # Also include discussion posts with tags that might not have logged an ActivityEvent
    post_tag_rows = list(
        DiscussionPost.objects.filter(
            created_at__gte=earliest_start,
            created_at__lte=now,
            tags__isnull=False,
        ).values_list("tags__id", "created_at")
    )

    # Bucket counts per (topic_id, window_index) where window 0 = current, 1..history_windows = past
    buckets = defaultdict(lambda: [0] * (history_windows + 1))
    cms = CountMinSketch(width=256, depth=4)

    def _bucket_event(tid, ts):
        if tid is None or ts is None:
            return
        age_days = (now - ts).total_seconds() / 86400.0
        if age_days < 0:
            return
        w_idx = int(age_days // window_days)
        if 0 <= w_idx <= history_windows:
            buckets[tid][w_idx] += 1
            if w_idx == 0:
                cms.add(f"topic:{tid}", 1)

    for tid, ts in events:
        _bucket_event(tid, ts)
    # Use post tags only if ActivityEvent stream is sparse (avoid double-counting seeded posts)
    if len(events) < 200:
        for tid, ts in post_tag_rows:
            _bucket_event(tid, ts)

    TopicTrendSnapshot.objects.filter(window_days=window_days).delete()

    snapshots = []
    spikes_detected = 0
    rel_errors = []

    for topic in topics:
        counts = buckets[topic.id]
        current_count = counts[0]
        hist = counts[1:]
        sketch_est = cms.query(f"topic:{topic.id}")

        if current_count > 0:
            rel_errors.append(abs(sketch_est - current_count) / current_count)

        baseline_mean = float(np.mean(hist)) if hist else 0.0
        baseline_std = float(np.std(hist)) if hist else 0.0
        eff_std = max(baseline_std, math.sqrt(max(baseline_mean, 1.0)), 2.0)

        z_score = (current_count - baseline_mean) / eff_std
        growth_rate = (
            ((current_count - baseline_mean) / baseline_mean) * 100.0
            if baseline_mean >= 1.0
            else (100.0 if current_count > 0 else 0.0)
        )

        is_spike = bool(z_score >= 3.0 and current_count >= 15 and growth_rate >= 100.0)
        if is_spike:
            spikes_detected += 1

        snapshots.append(
            TopicTrendSnapshot(
                topic=topic,
                window_days=window_days,
                current_count=current_count,
                sketch_estimate=sketch_est,
                baseline_mean=round(baseline_mean, 2),
                baseline_std=round(baseline_std, 2),
                z_score=round(float(z_score), 3),
                growth_rate=round(float(growth_rate), 1),
                is_spike=is_spike,
                computed_at=now,
            )
        )

    TopicTrendSnapshot.objects.bulk_create(snapshots)

    return {
        "topics_evaluated": len(snapshots),
        "spikes_detected": spikes_detected,
        "avg_cms_rel_error": round(float(np.mean(rel_errors)) if rel_errors else 0.0, 4),
    }


def get_topic_weekly_series(top_n=6, weeks=12):
    """
    Returns weekly activity series for the top N trending topics for Chart.js visualization.
    """
    now = timezone.now()
    start = now - timedelta(weeks=weeks)

    top_topic_ids = list(
        TopicTrendSnapshot.objects.order_by("-is_spike", "-current_count")
        .values_list("topic_id", flat=True)[:top_n]
    )
    if not top_topic_ids:
        top_topic_ids = list(Topic.objects.values_list("id", flat=True)[:top_n])

    topic_map = {t.id: t.name for t in Topic.objects.filter(id__in=top_topic_ids)}
    labels = [
        (now - timedelta(weeks=weeks - 1 - i)).strftime("%d %b")
        for i in range(weeks)
    ]

    series_counts = {tid: [0] * weeks for tid in top_topic_ids}
    rows = ActivityEvent.objects.filter(
        topic_id__in=top_topic_ids,
        created_at__gte=start,
        created_at__lte=now,
    ).values_list("topic_id", "created_at")

    for tid, ts in rows.iterator(chunk_size=2000):
        week_idx = int((ts - start).total_seconds() // (7 * 86400))
        if 0 <= week_idx < weeks:
            series_counts[tid][week_idx] += 1

    datasets = [
        {"topic": topic_map[tid], "counts": series_counts[tid]}
        for tid in top_topic_ids
        if tid in topic_map
    ]
    return {"labels": labels, "datasets": datasets}


# ==========================================
# 3. SPAM & ABNORMAL ACTIVITY DETECTION
#    (Isolation Forest + Behavioral Features)
# ==========================================

def _token_jaccard(text_a, text_b):
    wa = set(str(text_a).lower().split())
    wb = set(str(text_b).lower().split())
    if not wa or not wb:
        return 0.0
    return len(wa & wb) / len(wa | wb)


def extract_user_behavior_features():
    """
    Computes behavioral feature matrix across active non-admin members:
      [total_posts, max_posts_24h, max_posts_1h, duplicate_post_ratio,
       total_comments, max_comments_24h, total_events, max_events_24h]
    """
    users = list(
        User.objects.filter(is_active=True, is_superuser=False)
        .exclude(profile__role="admin")
        .only("id", "username", "first_name", "last_name")
    )
    if not users:
        return [], np.empty((0, 8)), {}

    posts_by_user = defaultdict(list)
    for uid, title, content, ts in DiscussionPost.objects.values_list(
        "author_id", "title", "content", "created_at"
    ).iterator(chunk_size=2000):
        posts_by_user[uid].append((ts, f"{title} {content[:200]}"))

    comments_by_user = defaultdict(list)
    for uid, ts in Comment.objects.values_list("author_id", "created_at").iterator(chunk_size=3000):
        comments_by_user[uid].append(ts)

    events_by_user = defaultdict(list)
    for uid, ts in ActivityEvent.objects.values_list("user_id", "created_at").iterator(chunk_size=5000):
        events_by_user[uid].append(ts)

    def _max_in_window(timestamps, window_seconds):
        if not timestamps:
            return 0
        ts_sorted = sorted(t.timestamp() for t in timestamps)
        best = 0
        left = 0
        for right, val in enumerate(ts_sorted):
            while val - ts_sorted[left] > window_seconds:
                left += 1
            best = max(best, right - left + 1)
        return best

    feature_rows = []
    evidence_map = {}

    for u in users:
        u_posts = posts_by_user.get(u.id, [])
        post_times = [p[0] for p in u_posts]
        post_texts = [p[1] for p in u_posts]

        max_posts_24h = _max_in_window(post_times, 86400)
        max_posts_1h = _max_in_window(post_times, 3600)

        # Duplicate / near-duplicate post ratio
        dup_posts = 0
        sample_texts = post_texts[-40:]
        for i in range(len(sample_texts)):
            for j in range(i):
                if _token_jaccard(sample_texts[i], sample_texts[j]) >= 0.65:
                    dup_posts += 1
                    break
        dup_ratio = (dup_posts / len(sample_texts)) if len(sample_texts) >= 2 else 0.0

        u_comments = comments_by_user.get(u.id, [])
        max_comments_24h = _max_in_window(u_comments, 86400)

        u_events = events_by_user.get(u.id, [])
        max_events_24h = _max_in_window(u_events, 86400)

        row = [
            float(len(u_posts)),
            float(max_posts_24h),
            float(max_posts_1h),
            round(float(dup_ratio), 4),
            float(len(u_comments)),
            float(max_comments_24h),
            float(len(u_events)),
            float(max_events_24h),
        ]
        feature_rows.append(row)
        evidence_map[u.id] = {
            "total_posts": len(u_posts),
            "max_posts_24h": max_posts_24h,
            "max_posts_1h": max_posts_1h,
            "duplicate_post_ratio": round(dup_ratio, 3),
            "total_comments": len(u_comments),
            "max_comments_24h": max_comments_24h,
            "total_events": len(u_events),
            "max_events_24h": max_events_24h,
        }

    return users, np.array(feature_rows, dtype=np.float64), evidence_map


def run_anomaly_detection(mode="hybrid", persist=True):
    """
    Detects spam accounts and abnormal activity patterns.
    Modes:
      - 'rule': simple rule baseline (high 24h post burst only)
      - 'hybrid': Isolation Forest (sklearn) + statistical behavioral outlier rules
    Returns summary dict + list of flagged user IDs (used for both UI and evaluation).
    """
    users, X, evidence_map = extract_user_behavior_features()
    if len(users) < 5:
        return {"users_scanned": len(users), "flags_created": 0, "flagged_user_ids": []}

    flagged = []

    if mode == "rule":
        for u in users:
            ev = evidence_map[u.id]
            if ev["max_posts_24h"] >= 10:
                flagged.append((u, 0.85, "high", "Burst Posting", f"{ev['max_posts_24h']} posts within 24 hours", ev))
    else:
        scaler = StandardScaler()
        X_scaled = scaler.fit_transform(X)

        iso = IsolationForest(n_estimators=150, contamination=0.10, random_state=42)
        iso.fit(X_scaled)
        # Convert decision_function (lower = more anomalous) to [0, 1] anomaly score
        raw_scores = -iso.decision_function(X_scaled)
        min_s, max_s = float(raw_scores.min()), float(raw_scores.max())
        span = (max_s - min_s) if max_s > min_s else 1.0
        norm_scores = (raw_scores - min_s) / span
        preds = iso.predict(X_scaled)  # -1 = outlier

        # Population z-scores for key spam signals
        burst_col = X[:, 1]
        dup_col = X[:, 3]
        comm_burst_col = X[:, 5]
        ev_burst_col = X[:, 7]

        burst_mean, burst_std = float(burst_col.mean()), max(float(burst_col.std()), 1.0)
        comm_mean, comm_std = float(comm_burst_col.mean()), max(float(comm_burst_col.std()), 1.0)
        ev_mean, ev_std = float(ev_burst_col.mean()), max(float(ev_burst_col.std()), 1.0)

        for idx, u in enumerate(users):
            ev = evidence_map[u.id]
            iso_outlier = preds[idx] == -1
            iso_score = float(norm_scores[idx])

            reasons = []
            flag_type = "Abnormal Activity Outlier"
            if ev["duplicate_post_ratio"] >= 0.45 and ev["total_posts"] >= 4:
                reasons.append(f"{int(ev['duplicate_post_ratio'] * 100)}% repetitive/duplicate posts")
                flag_type = "Repetitive Spam Content"
            if ev["max_posts_24h"] >= 8 or ((ev["max_posts_24h"] - burst_mean) / burst_std) >= 2.5:
                reasons.append(f"Posting burst ({ev['max_posts_24h']} posts in 24h, {ev['max_posts_1h']} in 1h)")
                flag_type = "Spam Burst Posting" if "Spam" not in flag_type else flag_type
            if ev["max_comments_24h"] >= 18 or ((ev["max_comments_24h"] - comm_mean) / comm_std) >= 2.8:
                reasons.append(f"Comment flooding ({ev['max_comments_24h']} comments in 24h)")
                flag_type = "Comment Flooding"
            if ev["max_events_24h"] >= 60 or ((ev["max_events_24h"] - ev_mean) / ev_std) >= 2.8:
                reasons.append(f"Automated scraping/save spike ({ev['max_events_24h']} events in 24h)")
                if flag_type == "Abnormal Activity Outlier":
                    flag_type = "Automated Velocity Spike"

            # Flag if Isolation Forest marks outlier WITH behavioral evidence OR strong spam signal
            if (iso_outlier and (reasons or iso_score >= 0.85)) or len(reasons) >= 2:
                if not reasons:
                    reasons.append(f"Multivariate Isolation Forest outlier (score={iso_score:.2f})")
                severity = "high" if (len(reasons) >= 2 or iso_score >= 0.78) else "medium"
                flagged.append((u, round(iso_score, 4), severity, flag_type, "; ".join(reasons), ev))

    if persist:
        AnomalyFlag.objects.filter(status="open").delete()
        for u, score, severity, flag_type, reason, ev in flagged:
            AnomalyFlag.objects.create(
                user=u,
                flag_type=flag_type,
                severity=severity,
                anomaly_score=score,
                reason=reason,
                evidence=ev,
                status="open",
            )

    return {
        "users_scanned": len(users),
        "flags_created": len(flagged),
        "flagged_user_ids": [u.id for u, *_ in flagged],
        "flagged_usernames": [u.username for u, *_ in flagged],
    }
