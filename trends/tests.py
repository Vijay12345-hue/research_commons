from django.test import TestCase

from trends.services import CountMinSketch


class StreamMiningSketchTests(TestCase):
    def test_count_min_sketch_accuracy(self):
        cms = CountMinSketch(width=256, depth=4)
        for _ in range(50):
            cms.add("topic:ml")
        for _ in range(15):
            cms.add("topic:iot")

        est_ml = cms.query("topic:ml")
        est_iot = cms.query("topic:iot")
        # Count-Min Sketch never underestimates
        self.assertGreaterEqual(est_ml, 50)
        self.assertGreaterEqual(est_iot, 15)
        self.assertLessEqual(est_ml - 50, 5)
