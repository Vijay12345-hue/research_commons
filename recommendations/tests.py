
from django.test import TestCase
from django.contrib.auth import get_user_model

from accounts.models import (
    Profile,
    Topic,
    MemberFollow,
    TopicFollow,
)

from research_library.models import (
    ResearchResource,
    SavedResearchItem,
)

from recommendations.services import (
    get_popular_resources,
    get_paper_recommendations,
    get_member_recommendations,
    get_also_saved_resources,
)

User = get_user_model()


class RecommendationServiceTests(TestCase):

    def setUp(self):
        self.user1 = User.objects.create_user(
            username="student_one",
            password="testpass123"
        )

        self.user2 = User.objects.create_user(
            username="researcher_two",
            password="testpass123"
        )

        self.user3 = User.objects.create_user(
            username="student_three",
            password="testpass123"
        )

        self.topic = Topic.objects.create(name="Machine Learning")

        self.profile1 = Profile.objects.create(
            user=self.user1,
            role="student",
            research_interests="Machine Learning"
        )

        self.profile2 = Profile.objects.create(
            user=self.user2,
            role="researcher",
            research_interests="Machine Learning"
        )

        self.profile1.topics.add(self.topic)
        self.profile2.topics.add(self.topic)

        self.resource1 = ResearchResource.objects.create(
            title="Introduction to Machine Learning",
            description="Machine Learning research",
            resource_type="paper",
            uploaded_by=self.user2
        )

        self.resource2 = ResearchResource.objects.create(
            title="Deep Learning Research",
            description="Neural networks and AI",
            resource_type="paper",
            uploaded_by=self.user2
        )

        self.resource3 = ResearchResource.objects.create(
            title="Computer Networks",
            description="Network architecture research",
            resource_type="paper",
            uploaded_by=self.user2
        )

    def test_popular_resources(self):
        SavedResearchItem.objects.create(
            user=self.user1,
            resource=self.resource1
        )

        SavedResearchItem.objects.create(
            user=self.user2,
            resource=self.resource1
        )

        results = list(get_popular_resources())

        self.assertEqual(results[0].id, self.resource1.id)

    def test_paper_recommendations(self):
        results = list(
            get_paper_recommendations(self.user1)
        )

        self.assertIn(self.resource1, results)

    def test_member_recommendations(self):
        results = get_member_recommendations(self.user1)

        self.assertIn(self.profile2, results)

    def test_followed_members_are_excluded(self):
        MemberFollow.objects.create(
            follower=self.user1,
            followed=self.user2
        )

        results = get_member_recommendations(self.user1)

        self.assertNotIn(self.profile2, results)

    def test_also_saved_recommendations(self):
        SavedResearchItem.objects.create(
            user=self.user1,
            resource=self.resource1
        )

        SavedResearchItem.objects.create(
            user=self.user2,
            resource=self.resource1
        )

        SavedResearchItem.objects.create(
            user=self.user1,
            resource=self.resource2
        )

        SavedResearchItem.objects.create(
            user=self.user2,
            resource=self.resource2
        )

        results = list(
            get_also_saved_resources(
                self.resource1,
                user=self.user3
            )
        )

        self.assertIn(self.resource2, results)
        self.assertNotIn(self.resource1, results)

    def test_new_user_gets_popular_recommendations(self):
        results = list(
            get_paper_recommendations(self.user3)
        )

        self.assertTrue(len(results) > 0)
