import json
import tempfile
import unittest
from pathlib import Path
from contextlib import closing

from subscriptions import Store
from releases import record, payload


class ReleaseTest(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)

        self.store = Store(
            Path(tmp.name) / "releases.sqlite",
            bytes(32)
        )

        self.store.initialize()

        with closing(self.store.connect()) as db, db:
            for sid, updates in (
                ("updates-enabled", 1),
                ("updates-disabled", 0)
            ):
                db.execute("""
                    INSERT INTO subscriptions (
                        id, endpoint_fingerprint,
                        subscription_ciphertext,
                        management_token_hash,
                        min_receive_raw,
                        notify_receivable,
                        notify_outgoing,
                        notify_updates,
                        created_at, updated_at,
                        language, show_amounts
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                """, (
                    sid, sid.encode(), b"fixture",
                    b"fixture", "0", 1, 0,
                    updates, 1, 1, "fr", 0
                ))

    def event(self, digit="a", baseline=False):
        return {
            "deploymentId": digit * 64,
            "version": "1.19.7",
            "revision": "b" * 40,
            "baseline": baseline
        }

    def queue(self):
        with closing(self.store.connect()) as db:
            return db.execute("""
                SELECT subscription_id, status
                FROM release_outbox
                ORDER BY id
            """).fetchall()

    def test_release_notification_focuses_existing_client_or_opens_home(self):
        notification = json.loads(payload({
            'language': 'fr', 'deployment_id': 'a' * 64, 'version': '1.19.7'
        }))['notification']
        self.assertEqual(notification['data']['onActionClick']['default'], {
            'operation': 'focusLastFocusedOrOpen', 'url': '/'
        })

    def test_baseline_no_notification(self):
        result = record(
            self.store,
            self.event(baseline=True)
        )
        self.assertEqual(result["queued"], 0)
        self.assertEqual(self.queue(), [])

    def test_only_opted_in_subscribers(self):
        record(self.store, self.event(baseline=True))
        result = record(self.store, self.event("c"))

        self.assertEqual(result["queued"], 1)
        self.assertEqual(
            self.queue(),
            [("updates-enabled", "pending")]
        )

    def test_duplicate_and_known_rollback(self):
        baseline = self.event(baseline=True)
        update = self.event("c")

        record(self.store, baseline)
        record(self.store, update)

        for event in (update, baseline):
            result = record(self.store, event)
            self.assertTrue(result["duplicate"])
            self.assertEqual(result["queued"], 0)

        self.assertEqual(len(self.queue()), 1)

    def test_optout_discards_pending(self):
        record(self.store, self.event(baseline=True))
        record(self.store, self.event("c"))

        with closing(self.store.connect()) as db, db:
            db.execute("""
                UPDATE subscriptions
                SET notify_updates=0
                WHERE id='updates-enabled'
            """)

        self.assertEqual(
            self.queue(),
            [("updates-enabled", "discarded")]
        )

    def test_invalid_events_rejected(self):
        with self.assertRaises(ValueError):
            record(self.store, self.event())

        event = self.event(baseline=True)
        event["deploymentId"] = "invalid"

        with self.assertRaises(ValueError):
            record(self.store, event)

        self.assertEqual(self.queue(), [])
