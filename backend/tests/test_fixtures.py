from collections import defaultdict
from datetime import timedelta
from unittest import TestCase

from app.fixtures import DEMO_AS_OF, demo_snapshots


class DemoFixtureTests(TestCase):
    def test_demo_archive_is_repeatable_and_in_observation_order(self):
        snapshots = list(demo_snapshots())
        self.assertEqual(snapshots, list(demo_snapshots()))
        self.assertEqual(sorted(snapshots, key=lambda row: (row.observed_at, row.mint)), snapshots)
        self.assertEqual(snapshots[-1].observed_at, DEMO_AS_OF)
        self.assertGreater(snapshots[-1].observed_at - snapshots[0].observed_at, timedelta(days=50))
        self.assertGreater(len(snapshots), 10_000)

        histories = defaultdict(list)
        for snapshot in snapshots:
            self.assertEqual(snapshot.observed_at, snapshot.recorded_at)
            self.assertLessEqual(snapshot.first_pool_at, snapshot.recorded_at)
            self.assertEqual(snapshot.source, "demo")
            histories[snapshot.mint].append(snapshot)
        self.assertIn("MOCHI", {rows[-1].symbol for rows in histories.values()})

        dead_histories = [rows for rows in histories.values() if rows[-1].status != "active"]
        self.assertGreater(len(dead_histories), 50)
        for rows in dead_histories:
            first_dead = next(i for i, row in enumerate(rows) if row.status != "active")
            self.assertGreater(first_dead, 0)
            self.assertTrue(all(row.status == rows[-1].status for row in rows[first_dead:]))
