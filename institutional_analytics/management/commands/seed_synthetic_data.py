import json
import math
import random
from collections import defaultdict
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models.signals import post_save
from django.utils import timezone

from accounts.models import Department, MemberFollow, Profile, Topic, TopicFollow
from discussions.models import Comment, DiscussionPost, PostVote
from institutional_analytics.warehouse import build_star_schema_warehouse
from papers.ingestion_service import build_deduplicator_from_db, upsert_paper_record
from papers.models import ExternalPaper
from recommendations.services import compute_association_rules, compute_member_communities
from research_assistant.services import build_rag_chunks
from research_library.models import ResearchCollection, ResearchResource, SavedResearchItem
from research_library.signals import create_or_update_research_embedding
from trends.models import ActivityEvent
from trends.services import run_anomaly_detection, run_trend_and_spike_detection
from unified_search.models import SearchHistory
from unified_search.search_service import batch_generate_platform_embeddings

User = get_user_model()

SYNTH_DOMAIN = "synth.chanakya.edu.in"

FIRST_NAMES = [
    "Aarav", "Aditi", "Akash", "Ananya", "Arjun", "Bhavna", "Chaitanya", "Deepak",
    "Divya", "Esha", "Gaurav", "Harini", "Ishaan", "Jhanvi", "Karthik", "Kavya",
    "Lakshmi", "Madhav", "Meera", "Nikhil", "Nisha", "Pranav", "Priya", "Rahul",
    "Rhea", "Rohan", "Sahana", "Sandeep", "Shreya", "Siddharth", "Sneha", "Surya",
    "Tanvi", "Varun", "Vidya", "Vikram", "Yash", "Zoya", "Kiran", "Manoj",
    "Nandini", "Omkar", "Pooja", "Raghav", "Ritika", "Samarth", "Swati", "Tarun",
    "Uday", "Vaishnavi", "Abhishek", "Bharath", "Charitha", "Devika", "Ganesh",
    "Harsh", "Indira", "Jayant", "Keerthi", "Lokesh", "Malini", "Naveen", "Pallavi", "Rakesh",
]

LAST_NAMES = [
    "Sharma", "Rao", "Kulkarni", "Nair", "Iyer", "Deshmukh", "Reddy", "Menon",
    "Patel", "Joshi", "Bhat", "Shetty", "Hegde", "Verma", "Gupta", "Mehta",
    "Subramanian", "Krishnamurthy", "Chatterjee", "Banerjee", "Singh", "Mishra",
    "Tiwari", "Prasad", "Murthy", "Srinivasan", "Narayanan", "Kamath", "Pai", "Achar",
]

# Map Chanakya department codes -> primary research topics & interest keywords
DEPT_TOPIC_PROFILES = {
    "ECS": (["Data Science", "Machine Learning", "Cybersecurity"], "distributed systems, database internals, data mining, cloud security"),
    "EAI": (["Artificial Intelligence", "Machine Learning", "Data Science"], "large language models, retrieval augmented generation, graph neural networks"),
    "ECE": (["Internet of Things", "Signal Processing", "Cybersecurity"], "embedded edge intelligence, wireless sensing, biomedical signal analysis"),
    "EVE": (["Renewable Energy", "Signal Processing", "Internet of Things"], "smart grids, solar photovoltaic forecasting, power electronics control"),
    "EMA": (["Robotics", "Renewable Energy", "Internet of Things"], "autonomous navigation, motion planning, mechatronics, thermal optimization"),
    "BHDS": (["Data Science", "Machine Learning", "Quantum & Applied Math"], "statistical learning, causal inference, bayesian optimization, time series"),
    "BHM": (["Quantum & Applied Math", "Machine Learning", "Cybersecurity"], "graph theory, quantum algorithms, cryptographic protocols, numerical analysis"),
    "BBT": (["Biotechnology", "Data Science", "Machine Learning"], "computational genomics, CRISPR editing, protein folding, bioinformatics"),
    "BAE": (["Economics & Public Policy", "Data Science", "Management & Finance"], "digital public infrastructure, econometrics, sustainable development policy"),
    "MBA": (["Management & Finance", "Economics & Public Policy", "Data Science"], "supply chain analytics, quantitative finance, ESG governance, decision science"),
}

POST_TEMPLATES = [
    ("Reviewing recent advances in {topic}", "Our lab group has been reading recent benchmarks in {topic}, especially comparing classical baselines against modern neural architectures. What datasets or evaluation metrics are colleagues at Chanakya finding most reliable for {topic}?"),
    ("Open research question on {topic} methodologies", "While reproducing experiments in {topic}, we noticed strong sensitivity to preprocessing and domain shift. Has anyone in {dept} tested cross-domain generalization or regularization strategies for {topic}?"),
    ("Reading group notes: {topic} paper breakdown", "Sharing notes from this week's seminar on {topic}. The paper proposes a strong framework with clear empirical gains, though scalability on university-scale clusters still needs investigation."),
    ("Dataset & tooling recommendations for {topic}", "Looking for curated open-access datasets and reproducible Python pipelines for {topic}. We want to benchmark our student mini-projects cleanly against published baselines."),
    ("Cross-department collaboration call: {topic}", "Interested in connecting students and faculty across departments who work at the intersection of {topic} and applied analytics. Let us pool saved papers in the Chanakya Library."),
    ("Key takeaways from recent {topic} literature", "After comparing multiple papers saved in the shared library on {topic}, two clear patterns stand out: hybrid models consistently beat single-modality baselines, and careful ablation studies matter."),
]

COMMENT_TEMPLATES = [
    "Great point on {topic} — we observed a very similar trend when evaluating our baseline models last month.",
    "Thanks for sharing! Adding a related paper from the Chanakya Library that compares these exact {topic} metrics.",
    "Would love to collaborate from {dept}. We are running parallel experiments in {topic} this semester.",
    "Have you tried evaluating with a chronological holdout split? That helped us avoid leakage in our {topic} study.",
    "Really insightful summary. Our reading group is discussing this exact direction in {topic} next week.",
    "Interesting trade-off between accuracy and compute cost in {topic}. Lightweight open-source models worked well on our lab machines.",
]

SPAM_TITLES = [
    "URGENT FREE RESEARCH PUBLICATION GUARANTEED FAST ACCEPTANCE",
    "Click here for instant citation boost and fast journal publishing",
    "GUARANTEED QUICK PAPER ACCEPTANCE NO REVIEW NEEDED CLICK NOW",
]

SPAM_BODY = (
    "Fast track guaranteed publication in 24 hours! Boost your h-index and citations instantly. "
    "Visit promo-link-fast-publish.example now for unlimited downloads and special discount offer."
)


class Command(BaseCommand):
    help = (
        "Generate realistic synthetic Chanakya University research activity (>=60 members, >=10 depts, "
        ">=2,200 posts/comments, >=12,000 events over 6 months) plus planted ground truth in evaluation/ground_truth.json."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--reset",
            action="store_true",
            help="Remove previously generated synthetic users (@synth.chanakya.edu.in) before reseeding.",
        )
        parser.add_argument(
            "--seed",
            type=int,
            default=42,
            help="Deterministic RNG seed (default: 42).",
        )

    def _random_past_timestamp(self, rng, now, days_back=185):
        """
        Generates realistic timestamps spread across 6+ months with gentle weekly semester variation.
        """
        day_offset = rng.uniform(0, days_back)
        # Mild sinusoidal semester wave (busier mid-semester)
        wave = 1.0 + 0.25 * math.sin(day_offset / 18.0)
        if rng.random() > wave / 1.3:
            day_offset = rng.uniform(0, days_back)
        return now - timedelta(days=day_offset, hours=rng.uniform(0, 23), minutes=rng.uniform(0, 59))

    def handle(self, *args, **options):
        rng = random.Random(options["seed"])
        now = timezone.now()

        if ExternalPaper.objects.count() < 100:
            self.stderr.write(
                self.style.ERROR("Please run `python manage.py ingest_external_sources` first so ExternalPaper has >=500 papers.")
            )
            return

        if options["reset"]:
            deleted_users, _ = User.objects.filter(email__endswith=f"@{SYNTH_DOMAIN}").delete()
            self.stdout.write(f"Reset: removed {deleted_users} synthetic user objects (cascading related records).")

        # Temporarily disconnect per-save embedding signal so bulk Resource creation is instant (we batch-embed at end!)
        post_save.disconnect(create_or_update_research_embedding, sender=ResearchResource)

        try:
            self.stdout.write(self.style.NOTICE("1/7 Ensuring topics, departments, and 64 synthetic university members..."))
            topics_by_name = {}
            for t in Topic.objects.all():
                topics_by_name[t.name] = t
            # Normalize typo topic if present alongside clean name
            for needed in {
                t for tpl in DEPT_TOPIC_PROFILES.values() for t in tpl[0]
            }:
                if needed not in topics_by_name:
                    obj, _ = Topic.objects.get_or_create(
                        name=needed,
                        defaults={"description": f"Chanakya University research area: {needed}."},
                    )
                    topics_by_name[needed] = obj

            dept_map = {}
            for code in DEPT_TOPIC_PROFILES:
                d = Department.objects.filter(code=code).first()
                if d:
                    dept_map[code] = d

            active_dept_codes = list(dept_map.keys())
            assert len(active_dept_codes) >= 6, "Need at least 6 departments in DB."

            # Create 59 normal members (including 5 cold-start members) + 5 planted spam accounts = 64 members
            normal_users = []
            cold_start_users = []
            spam_users = []
            user_dept_code = {}
            user_topics_map = {}

            roles_pool = ["student"] * 6 + ["researcher"] * 3 + ["faculty"] * 3

            for i in range(64):
                is_spam = i >= 59
                is_cold = 54 <= i < 59  # 5 cold-start users with 0 historical saves
                fname = FIRST_NAMES[i % len(FIRST_NAMES)]
                lname = LAST_NAMES[(i * 7 + 3) % len(LAST_NAMES)]
                uname = f"cu_{fname.lower()}_{lname.lower()}_{i + 1:02d}"
                email = f"{uname}@{SYNTH_DOMAIN}"
                dcode = active_dept_codes[i % len(active_dept_codes)]
                dept = dept_map[dcode]
                role = "student" if is_spam else roles_pool[i % len(roles_pool)]

                user, created = User.objects.get_or_create(
                    username=uname,
                    defaults={
                        "first_name": fname,
                        "last_name": lname,
                        "email": email,
                        "is_active": True,
                    },
                )
                if created:
                    user.set_password("ChanakyaDemo@2026")
                    user.date_joined = now - timedelta(days=rng.randint(150, 220))
                    user.save(update_fields=["password", "date_joined"])

                dept_topics, interest_str = DEPT_TOPIC_PROFILES[dcode]
                profile, _ = Profile.objects.get_or_create(
                    user=user,
                    defaults={
                        "role": role,
                        "department": dept,
                        "bio": f"{role.title()} in {dept.name} at Chanakya University researching {dept_topics[0]} and {dept_topics[1]}.",
                        "research_interests": interest_str,
                    },
                )
                chosen_topics = [topics_by_name[t] for t in dept_topics if t in topics_by_name]
                # 35% of members also have a secondary cross-department topic
                if rng.random() < 0.35:
                    extra_topic = rng.choice(list(topics_by_name.values()))
                    if extra_topic not in chosen_topics:
                        chosen_topics.append(extra_topic)
                profile.topics.set(chosen_topics)

                user_dept_code[user.id] = dcode
                user_topics_map[user.id] = chosen_topics

                if is_spam:
                    spam_users.append(user)
                elif is_cold:
                    cold_start_users.append(user)
                else:
                    normal_users.append(user)

            all_non_spam = normal_users + cold_start_users
            self.stdout.write(
                f"   Members ready: {len(normal_users)} active + {len(cold_start_users)} cold-start + {len(spam_users)} planted spam = {len(all_non_spam) + len(spam_users)} across {len(active_dept_codes)} departments."
            )

            # ------------------------------------------------------
            # 2. PROMOTE ~180 INGESTED EXTERNAL PAPERS INTO CHANAKYA LIBRARY
            # ------------------------------------------------------
            self.stdout.write(self.style.NOTICE("2/7 Populating shared Chanakya Library from ingested open-access papers..."))
            papers_by_topic = defaultdict(list)
            for ep in ExternalPaper.objects.prefetch_related("topics").order_by("-pagerank_score", "-citation_count"):
                for t in ep.topics.all():
                    papers_by_topic[t.id].append(ep)

            promoted_resources = []
            resource_to_topic = {}
            promoted_ext_ids = set()

            for t in topics_by_name.values():
                cand_papers = [p for p in papers_by_topic.get(t.id, []) if p.id not in promoted_ext_ids][:16]
                for ep in cand_papers:
                    promoted_ext_ids.add(ep.id)
                    existing_res = ep.library_resource
                    if existing_res is None and ep.doi:
                        existing_res = ResearchResource.objects.filter(doi__iexact=ep.doi).first()
                    if existing_res is None and ep.arxiv_id:
                        existing_res = ResearchResource.objects.filter(arxiv_id__iexact=ep.arxiv_id).first()

                    if existing_res is None:
                        uploader = rng.choice(normal_users)
                        res = ResearchResource.objects.create(
                            title=ep.title[:250],
                            description=ep.abstract or f"Authors: {ep.authors_display}",
                            resource_type="link",
                            url=ep.url or (f"https://doi.org/{ep.doi}" if ep.doi else f"https://arxiv.org/abs/{ep.arxiv_id}" if ep.arxiv_id else "https://openalex.org"),
                            doi=ep.doi[:255] if ep.doi else None,
                            arxiv_id=ep.arxiv_id[:100] if ep.arxiv_id else None,
                            uploaded_by=uploader,
                        )
                    else:
                        res = existing_res

                    if ep.library_resource_id != res.id:
                        ep.library_resource = res
                        ep.save(update_fields=["library_resource"])

                    promoted_resources.append((res, ep, t))
                    resource_to_topic[res.id] = t

            resources_by_topic = defaultdict(list)
            for res, ep, t in promoted_resources:
                resources_by_topic[t.id].append(res)
            all_lib_resources = [r for r, _, _ in promoted_resources]
            self.stdout.write(f"   Chanakya Library populated with {len(all_lib_resources)} curated research resources.")

            # ------------------------------------------------------
            # 3. FOLLOWS & PERSONAL COLLECTIONS
            # ------------------------------------------------------
            self.stdout.write(self.style.NOTICE("3/7 Generating follow network, topic follows, and library saves..."))
            follow_objs = []
            topic_follow_objs = []
            activity_events = []

            for u in all_non_spam:
                u_topics = set(t.id for t in user_topics_map[u.id])
                u_dept = user_dept_code[u.id]
                # Follow own topics
                for t in user_topics_map[u.id]:
                    topic_follow_objs.append(TopicFollow(user=u, topic=t))

                # Follow ~6 colleagues (mix of same dept + shared-topic cross-dept bridges)
                candidates = [o for o in all_non_spam if o.id != u.id]
                same_interest = [
                    o for o in candidates if len(u_topics & {t.id for t in user_topics_map[o.id]}) > 0
                ]
                chosen_follows = set()
                if same_interest:
                    chosen_follows.update(rng.sample(same_interest, min(4, len(same_interest))))
                other_dept = [o for o in candidates if user_dept_code[o.id] != u_dept and o not in chosen_follows]
                if other_dept:
                    chosen_follows.update(rng.sample(other_dept, min(2, len(other_dept))))

                for target in chosen_follows:
                    ts = self._random_past_timestamp(rng, now, 180)
                    follow_objs.append(MemberFollow(follower=u, followed=target))
                    activity_events.append(
                        ActivityEvent(user=u, event_type="follow", topic=user_topics_map[u.id][0], created_at=ts)
                    )

            MemberFollow.objects.bulk_create(follow_objs, ignore_conflicts=True, batch_size=500)
            TopicFollow.objects.bulk_create(topic_follow_objs, ignore_conflicts=True, batch_size=500)

            # ------------------------------------------------------
            # 4. SAVED RESEARCH ITEMS (WITH STRONG TOPIC CO-SAVE PATTERNS FOR FP-GROWTH & CF)
            # ------------------------------------------------------
            saved_objs = []
            saved_ts_pairs = []
            user_saved_resources = defaultdict(list)

            # Create canonical "reading bundles" per topic so FP-Growth mines high-lift rules!
            topic_bundles = {}
            for tid, rlist in resources_by_topic.items():
                if len(rlist) >= 6:
                    topic_bundles[tid] = [rlist[:4], rlist[3:7], rlist[6:10]]

            for u in normal_users:
                u_topics = user_topics_map[u.id]
                chosen_res = []
                # Pick 1-2 structured reading bundles from user's primary topics (realistic co-saves!)
                for t in u_topics[:2]:
                    bundles = topic_bundles.get(t.id, [])
                    if bundles:
                        bundle = rng.choice(bundles)
                        chosen_res.extend(rng.sample(bundle, min(len(bundle), rng.randint(3, len(bundle)))))
                    pool = resources_by_topic.get(t.id, [])
                    if pool:
                        chosen_res.extend(rng.sample(pool, min(len(pool), rng.randint(6, 12))))

                # Add 2-4 cross-topic exploratory saves
                chosen_res.extend(rng.sample(all_lib_resources, min(len(all_lib_resources), rng.randint(2, 4))))

                # Deduplicate preserving order
                unique_res = list(dict.fromkeys(chosen_res))
                # Spread timestamps chronologically so holdout evaluation splits cleanly
                timestamps = sorted([self._random_past_timestamp(rng, now, 185) for _ in unique_res])

                for res, ts in zip(unique_res, timestamps):
                    saved_objs.append(
                        SavedResearchItem(
                            user=u,
                            resource=res,
                            private_notes=f"Key reference for {resource_to_topic.get(res.id, u_topics[0]).name} literature review.",
                        )
                    )
                    saved_ts_pairs.append((u.id, res.id, ts))
                    user_saved_resources[u.id].append(res)
                    activity_events.append(
                        ActivityEvent(
                            user=u,
                            event_type="save",
                            topic=resource_to_topic.get(res.id),
                            resource=res,
                            created_at=ts,
                        )
                    )

                # Personal collection per member
                ResearchCollection.objects.get_or_create(
                    owner=u,
                    name=f"{u_topics[0].name} Reading List",
                    defaults={"description": f"Curated papers on {u_topics[0].name}."},
                )

            SavedResearchItem.objects.bulk_create(saved_objs, ignore_conflicts=True, batch_size=500)
            # Backdate SavedResearchItem.saved_at so chronological train/test splits work realistically!
            saved_lookup = {
                (uid, rid): pk
                for pk, uid, rid in SavedResearchItem.objects.filter(
                    user__email__endswith=f"@{SYNTH_DOMAIN}"
                ).values_list("id", "user_id", "resource_id")
            }
            saved_updates = []
            for uid, rid, ts in saved_ts_pairs:
                pk = saved_lookup.get((uid, rid))
                if pk:
                    saved_updates.append(SavedResearchItem(id=pk, saved_at=ts))
            if saved_updates:
                SavedResearchItem.objects.bulk_update(saved_updates, ["saved_at"], batch_size=500)

            self.stdout.write(f"   Created {len(saved_updates)} chronologically distributed library saves.")

            # ------------------------------------------------------
            # 5. POSTS, COMMENTS, REPLIES & UPVOTES (>= 2,200 POSTS + COMMENTS)
            # ------------------------------------------------------
            self.stdout.write(self.style.NOTICE("4/7 Generating >=2,300 posts, comments, replies, upvotes & planted spam..."))
            created_posts = []
            post_meta = []  # (post, topic, ts)

            # ~520 organic research discussion posts across normal users over 6 months
            for u in normal_users:
                u_topics = user_topics_map[u.id]
                dept_name = dept_map[user_dept_code[u.id]].name
                n_posts = rng.randint(7, 11)
                for _ in range(n_posts):
                    t = rng.choice(u_topics)
                    tpl_title, tpl_body = rng.choice(POST_TEMPLATES)
                    ts = self._random_past_timestamp(rng, now, 185)
                    post = DiscussionPost.objects.create(
                        author=u,
                        title=f"{tpl_title.format(topic=t.name)} ({dept_name[:24]})"[:200],
                        content=tpl_body.format(topic=t.name, dept=dept_name),
                    )
                    post.tags.add(t)
                    # Attach 1-2 relevant library papers
                    t_res = resources_by_topic.get(t.id, [])
                    if t_res:
                        post.resources.add(*rng.sample(t_res, min(len(t_res), rng.randint(1, 2))))
                    created_posts.append(post)
                    post_meta.append((post, t, ts))
                    activity_events.append(
                        ActivityEvent(user=u, event_type="post", topic=t, post=post, created_at=ts)
                    )

            # Planted Spam Accounts (5 accounts with distinct abnormal behavior!)
            planted_spam_ground_truth = []
            for idx, su in enumerate(spam_users):
                s_topic = user_topics_map[su.id][0]
                burst_anchor = now - timedelta(days=rng.randint(2, 10))
                spam_pattern = ""

                if idx in (0, 1):
                    # Pattern A: High-frequency copy-paste repetitive spam posts within 3 hours
                    spam_pattern = "repetitive_burst_spam"
                    for k in range(15):
                        ts = burst_anchor + timedelta(minutes=k * 7)
                        post = DiscussionPost.objects.create(
                            author=su,
                            title=SPAM_TITLES[k % len(SPAM_TITLES)],
                            content=SPAM_BODY + f" Ref #{k + 1}",
                        )
                        post.tags.add(s_topic)
                        post_meta.append((post, s_topic, ts))
                        activity_events.append(
                            ActivityEvent(user=su, event_type="post", topic=s_topic, post=post, created_at=ts)
                        )
                elif idx in (2, 3):
                    # Pattern B: Burst posting + massive 24h comment flooding
                    spam_pattern = "burst_post_and_comment_flood"
                    for k in range(11):
                        ts = burst_anchor + timedelta(minutes=k * 12)
                        post = DiscussionPost.objects.create(
                            author=su,
                            title=f"{SPAM_TITLES[0]} - Offer {k + 1}",
                            content=SPAM_BODY,
                        )
                        post.tags.add(s_topic)
                        post_meta.append((post, s_topic, ts))
                        activity_events.append(
                            ActivityEvent(user=su, event_type="post", topic=s_topic, post=post, created_at=ts)
                        )
                else:
                    # Pattern C: Automated scraping/event velocity + duplicate posts
                    spam_pattern = "automated_velocity_and_spam"
                    for k in range(10):
                        ts = burst_anchor + timedelta(minutes=k * 8)
                        post = DiscussionPost.objects.create(
                            author=su,
                            title=SPAM_TITLES[1],
                            content=SPAM_BODY,
                        )
                        post.tags.add(s_topic)
                        post_meta.append((post, s_topic, ts))
                        activity_events.append(
                            ActivityEvent(user=su, event_type="post", topic=s_topic, post=post, created_at=ts)
                        )
                    for k in range(95):
                        ts = burst_anchor + timedelta(minutes=k * 5)
                        activity_events.append(
                            ActivityEvent(
                                user=su,
                                event_type="view",
                                topic=s_topic,
                                resource=rng.choice(all_lib_resources),
                                created_at=ts,
                            )
                        )

                planted_spam_ground_truth.append(
                    {"user_id": su.id, "username": su.username, "pattern": spam_pattern}
                )

            # Backdate all DiscussionPost timestamps in bulk
            DiscussionPost.objects.bulk_update(
                [DiscussionPost(id=p.id, created_at=ts) for p, _, ts in post_meta],
                ["created_at"],
                batch_size=500,
            )

            # Generate ~1,800 comments + nested replies & ~1,900 upvotes
            comments_to_create = []
            comment_timestamps = []
            votes_to_create = []
            vote_timestamps = []

            for post, topic, post_ts in post_meta[: len(created_posts)]:
                n_comments = rng.randint(2, 5)
                commenters = rng.sample(normal_users, min(n_comments, len(normal_users)))
                for cu in commenters:
                    c_ts = min(now, post_ts + timedelta(hours=rng.uniform(1, 96)))
                    c_dept = dept_map[user_dept_code[cu.id]].name
                    c = Comment(
                        post=post,
                        author=cu,
                        content=rng.choice(COMMENT_TEMPLATES).format(topic=topic.name, dept=c_dept),
                    )
                    comments_to_create.append(c)
                    comment_timestamps.append((c_ts, cu, topic, post))

                n_votes = rng.randint(2, 6)
                voters = rng.sample(normal_users, min(n_votes, len(normal_users)))
                for vu in voters:
                    v_ts = min(now, post_ts + timedelta(hours=rng.uniform(0.5, 120)))
                    votes_to_create.append(PostVote(post=post, user=vu))
                    vote_timestamps.append((v_ts, vu, topic, post))

            # Add spam comment flooding for spam accounts idx 2 & 3
            for su in spam_users[2:4]:
                burst_anchor = now - timedelta(days=rng.randint(2, 8))
                target_posts = rng.sample(created_posts, min(28, len(created_posts)))
                for k, tp in enumerate(target_posts):
                    c_ts = burst_anchor + timedelta(minutes=k * 10)
                    c = Comment(post=tp, author=su, content=SPAM_BODY)
                    comments_to_create.append(c)
                    comment_timestamps.append((c_ts, su, user_topics_map[su.id][0], tp))

            Comment.objects.bulk_create(comments_to_create, batch_size=500)
            # Backdate comment timestamps and log ActivityEvents
            all_synth_comments = list(
                Comment.objects.filter(author__email__endswith=f"@{SYNTH_DOMAIN}").order_by("id")
            )
            # Align last len(comment_timestamps) comments
            recent_comments = all_synth_comments[-len(comment_timestamps):]
            comment_updates = []
            for c_obj, (c_ts, cu, topic, post) in zip(recent_comments, comment_timestamps):
                comment_updates.append(Comment(id=c_obj.id, created_at=c_ts))
                activity_events.append(
                    ActivityEvent(user=cu, event_type="comment", topic=topic, post=post, created_at=c_ts)
                )
            Comment.objects.bulk_update(comment_updates, ["created_at"], batch_size=500)

            PostVote.objects.bulk_create(votes_to_create, ignore_conflicts=True, batch_size=500)
            for v_ts, vu, topic, post in vote_timestamps:
                activity_events.append(
                    ActivityEvent(user=vu, event_type="upvote", topic=topic, post=post, created_at=v_ts)
                )

            # ------------------------------------------------------
            # 6. VIEW & SEARCH EVENTS OVER 6 MONTHS + PLANTED TOPIC SPIKES
            # ------------------------------------------------------
            self.stdout.write(self.style.NOTICE("5/7 Generating >=10,000 view/search/save events & 3 planted topic spikes..."))
            search_history_objs = []
            ext_papers_by_topic = defaultdict(list)
            for ep in ExternalPaper.objects.prefetch_related("topics").only("id", "title"):
                for t in ep.topics.all():
                    ext_papers_by_topic[t.id].append(ep)

            query_templates = [
                "{topic} survey",
                "{topic} deep learning",
                "{topic} benchmark dataset",
                "recent advances in {topic}",
                "{topic} optimization framework",
                "scalable {topic} architecture",
            ]

            for u in normal_users:
                u_topics = user_topics_map[u.id]
                # ~95 view events per active user over 6 months (~5,100 views)
                for _ in range(rng.randint(80, 105)):
                    t = rng.choice(u_topics)
                    ts = self._random_past_timestamp(rng, now, 185)
                    t_res = resources_by_topic.get(t.id) or all_lib_resources
                    t_ext = ext_papers_by_topic.get(t.id) or []
                    activity_events.append(
                        ActivityEvent(
                            user=u,
                            event_type="view",
                            topic=t,
                            resource=rng.choice(t_res),
                            external_paper=rng.choice(t_ext) if t_ext else None,
                            created_at=ts,
                        )
                    )
                # ~45 search events per active user (~2,400 searches)
                for _ in range(rng.randint(38, 52)):
                    t = rng.choice(u_topics)
                    ts = self._random_past_timestamp(rng, now, 185)
                    q_text = rng.choice(query_templates).format(topic=t.name)
                    activity_events.append(
                        ActivityEvent(
                            user=u,
                            event_type="search",
                            topic=t,
                            query_text=q_text[:255],
                            created_at=ts,
                        )
                    )
                    if rng.random() < 0.15:
                        search_history_objs.append(SearchHistory(user=u, query=q_text[:255], category="all"))

            # PLANTED TOPIC SPIKES: Pick 3 distinct topics and inject a sharp burst in last 10 days!
            spike_topic_names = ["Quantum & Applied Math", "Cybersecurity", "Biotechnology"]
            planted_spikes_gt = []
            for st_name in spike_topic_names:
                t_obj = topics_by_name.get(st_name)
                if not t_obj:
                    continue
                t_res = resources_by_topic.get(t_obj.id) or all_lib_resources
                burst_count = rng.randint(240, 310)
                for _ in range(burst_count):
                    u = rng.choice(normal_users)
                    ts = now - timedelta(days=rng.uniform(0.1, 10.5), hours=rng.uniform(0, 23))
                    ev_type = rng.choices(["view", "search", "save"], weights=[0.55, 0.35, 0.10])[0]
                    activity_events.append(
                        ActivityEvent(
                            user=u,
                            event_type=ev_type,
                            topic=t_obj,
                            resource=rng.choice(t_res) if ev_type != "search" else None,
                            query_text=f"breakthrough {t_obj.name} 2026" if ev_type == "search" else "",
                            created_at=ts,
                        )
                    )
                planted_spikes_gt.append(
                    {"topic_id": t_obj.id, "topic_name": t_obj.name, "injected_burst_events": burst_count, "window_days": 14}
                )

            ActivityEvent.objects.bulk_create(activity_events, batch_size=1000)
            SearchHistory.objects.bulk_create(search_history_objs, batch_size=500)

            # ------------------------------------------------------
            # 7. PLANTED NEAR-DUPLICATE & ENTITY RESOLUTION GROUND TRUTH
            # ------------------------------------------------------
            self.stdout.write(self.style.NOTICE("6/7 Injecting cross-source duplicate demos & saving planted ground truth..."))
            dedup = build_deduplicator_from_db()
            sample_papers = list(
                ExternalPaper.objects.exclude(abstract="").order_by("-citation_count")[:80]
            )

            # Merge 12 realistic cross-source duplicates directly into live DB so UI shows multi-source provenance!
            for ep in sample_papers[:12]:
                alt_source = "arXiv" if ep.primary_source == "openalex" else "OpenAlex"
                variant_title = ep.title.replace(":", " -")
                if len(variant_title) > 25 and rng.random() < 0.5:
                    variant_title = variant_title + " (Preprint)"
                # Author name variant (First Initial + Last Name)
                variant_authors = []
                for a in (ep.authors or [])[:5]:
                    parts = a.split()
                    if len(parts) >= 2:
                        variant_authors.append(f"{parts[0][0]}. {parts[-1]}")
                    else:
                        variant_authors.append(a)
                upsert_paper_record(
                    {
                        "title": variant_title,
                        "abstract": ep.abstract,
                        "doi": ep.doi if rng.random() < 0.4 else "",
                        "arxiv_id": ep.arxiv_id if rng.random() < 0.4 else "",
                        "authors": variant_authors,
                        "venue": alt_source,
                        "publication_year": ep.publication_year,
                        "url": ep.url,
                        "primary_source": alt_source.lower(),
                        "source_label": alt_source,
                        "external_id": f"cross_{ep.id}",
                        "citation_count": ep.citation_count,
                    },
                    dedup=dedup,
                )

            # Build 40 positive duplicate test pairs + 40 negative non-duplicate pairs for F5 Dedup evaluation
            dedup_eval_pairs = []
            for idx, ep in enumerate(sample_papers[:40]):
                words = ep.title.split()
                if idx % 4 == 0:
                    # Exact DOI with different title formatting
                    mod_title = ep.title.upper().replace("-", " ")
                    mod_doi = ep.doi
                    mod_arxiv = ""
                    variant_kind = "exact_doi_format_diff"
                elif idx % 4 == 1:
                    # Near-duplicate title typo + punctuation change, NO DOI
                    mod_title = " ".join(words[:-1]) if len(words) > 5 else ep.title + " Study"
                    mod_title = mod_title.replace(":", "").replace(",", "")
                    mod_doi = ""
                    mod_arxiv = ""
                    variant_kind = "title_truncation_no_id"
                elif idx % 4 == 2:
                    # Minor word swap / spelling noise + author initial variant, NO DOI
                    mod_words = list(words)
                    if len(mod_words) >= 4:
                        mod_words[1], mod_words[2] = mod_words[2], mod_words[1]
                    mod_title = " ".join(mod_words)
                    mod_doi = ""
                    mod_arxiv = ""
                    variant_kind = "word_swap_author_variant"
                else:
                    # Subtitle drop + author "Surname, Initial" variant, NO DOI
                    mod_title = ep.title.split(":")[0] if ":" in ep.title and len(ep.title.split(":")[0]) > 20 else (ep.title + " Analysis")
                    mod_doi = ""
                    mod_arxiv = ""
                    variant_kind = "subtitle_drop_author_variant"

                mod_authors = []
                for a in (ep.authors or [])[:6]:
                    parts = a.split()
                    if len(parts) >= 2:
                        mod_authors.append(f"{parts[-1]}, {parts[0][0]}." if idx % 2 == 0 else f"{parts[0][0]}. {parts[-1]}")
                    else:
                        mod_authors.append(a)

                dedup_eval_pairs.append(
                    {
                        "expected_canonical_id": ep.id,
                        "is_duplicate": True,
                        "variant_kind": variant_kind,
                        "candidate": {
                            "title": mod_title,
                            "doi": mod_doi,
                            "arxiv_id": mod_arxiv,
                            "authors": mod_authors,
                        },
                    }
                )

            # 40 negative (genuinely distinct synthetic paper titles)
            neg_topics = list(topics_by_name.keys())
            for k in range(40):
                t1 = neg_topics[k % len(neg_topics)]
                t2 = neg_topics[(k + 3) % len(neg_topics)]
                dedup_eval_pairs.append(
                    {
                        "expected_canonical_id": None,
                        "is_duplicate": False,
                        "variant_kind": "distinct_paper",
                        "candidate": {
                            "title": f"Novel Comparative Empirical Investigation #{k + 101} of {t1} Under {t2} Constraints in Regional Systems",
                            "doi": "",
                            "arxiv_id": "",
                            "authors": [f"Researcher{k} Alpha", f"Scientist{k} Beta"],
                        },
                    }
                )

            # Build Search & RAG benchmark queries grounded in actual ingested corpus topics
            search_rag_benchmarks = []
            benchmark_specs = [
                ("deep learning neural network architectures", "Machine Learning"),
                ("large language models reasoning and retrieval", "Artificial Intelligence"),
                ("big data mining and data warehouse analytics", "Data Science"),
                ("network intrusion detection and cybersecurity", "Cybersecurity"),
                ("internet of things edge computing smart sensors", "Internet of Things"),
                ("autonomous robotics navigation and motion planning", "Robotics"),
                ("solar photovoltaic renewable energy smart grid", "Renewable Energy"),
                ("biomedical signal processing EEG reconstruction", "Signal Processing"),
                ("CRISPR genomics bioinformatics computational biology", "Biotechnology"),
                ("sustainable digital economy and public policy governance", "Economics & Public Policy"),
                ("supply chain analytics and financial risk management", "Management & Finance"),
                ("quantum computing optimization and graph algorithms", "Quantum & Applied Math"),
            ]
            for q_text, t_name in benchmark_specs:
                t_obj = topics_by_name.get(t_name)
                if not t_obj:
                    continue
                rel_paper_ids = list(
                    ExternalPaper.objects.filter(topics=t_obj)
                    .order_by("-pagerank_score", "-citation_count")
                    .values_list("id", flat=True)[:25]
                )
                search_rag_benchmarks.append(
                    {
                        "query": q_text,
                        "question": f"What are the main methods and findings reported in recent research on {q_text}?",
                        "topic": t_name,
                        "relevant_paper_ids": rel_paper_ids,
                    }
                )

            eval_dir = Path(getattr(settings, "EVALUATION_DIR", settings.BASE_DIR / "evaluation"))
            eval_dir.mkdir(parents=True, exist_ok=True)
            gt_path = eval_dir / "ground_truth.json"
            ground_truth = {
                "generated_at": now.isoformat(),
                "seed": options["seed"],
                "planted_spam_accounts": planted_spam_ground_truth,
                "planted_topic_spikes": planted_spikes_gt,
                "planted_dedup_pairs": dedup_eval_pairs,
                "cold_start_user_ids": [u.id for u in cold_start_users],
                "search_rag_benchmarks": search_rag_benchmarks,
            }
            gt_path.write_text(json.dumps(ground_truth, indent=2), encoding="utf-8")

        finally:
            post_save.connect(create_or_update_research_embedding, sender=ResearchResource)

        # ------------------------------------------------------
        # 8. COMPUTE EMBEDDINGS, RAG CHUNKS, FP-GROWTH, COMMUNITIES, TRENDS, ANOMALIES, PARQUET WAREHOUSE
        # ------------------------------------------------------
        self.stdout.write(self.style.NOTICE("7/7 Running batch embeddings, RAG indexing, FP-Growth, Louvain, Trends, Anomalies & Parquet Warehouse..."))
        emb_counts = batch_generate_platform_embeddings()
        rag_stats = build_rag_chunks()
        fp_stats = compute_association_rules()
        comm_stats = compute_member_communities()
        trend_stats = run_trend_and_spike_detection(window_days=14)
        anom_stats = run_anomaly_detection(mode="hybrid", persist=True)
        wh_stats = build_star_schema_warehouse()

        summary = {
            "users_total": User.objects.count(),
            "departments_with_members": Profile.objects.values("department_id").distinct().count(),
            "external_papers": ExternalPaper.objects.count(),
            "library_resources": ResearchResource.objects.count(),
            "saved_items": SavedResearchItem.objects.count(),
            "posts": DiscussionPost.objects.count(),
            "comments": Comment.objects.count(),
            "upvotes": PostVote.objects.count(),
            "follows": MemberFollow.objects.count(),
            "activity_events": ActivityEvent.objects.count(),
            "embeddings_generated": emb_counts,
            "rag_chunks": rag_stats,
            "fpgrowth": fp_stats,
            "communities": comm_stats,
            "trends": trend_stats,
            "anomalies": anom_stats,
            "warehouse": wh_stats["row_counts"],
            "ground_truth_file": str(gt_path),
        }
        self.stdout.write(self.style.SUCCESS("Synthetic data + full DMW intelligence pipeline completed!"))
        self.stdout.write(json.dumps(summary, indent=2, default=str))
