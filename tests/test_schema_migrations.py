import tempfile
import unittest
from pathlib import Path
from contextlib import closing

from subscriptions import Store


class SchemaMigrationTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(
            Path(self.tmp.name) / "test.sqlite",
            bytes(32)
        )

    def version(self):
        with closing(self.store.connect()) as db:
            return db.execute(
                "PRAGMA user_version"
            ).fetchone()[0]

    def test_fresh_database(self):
        self.store.initialize()
        self.assertEqual(self.version(), 4)

    def test_migration_from_v1(self):
        self.store.initialize_base()
        self.assertEqual(self.version(), 1)
        self.store.initialize()
        self.assertEqual(self.version(), 4)

    def test_idempotent_initialization(self):
        for _ in range(3):
            self.store.initialize()
            self.assertEqual(self.version(), 4)

    def test_integrity_and_schema(self):
        self.store.initialize()

        with closing(self.store.connect()) as db:
            self.assertEqual(
                db.execute("PRAGMA integrity_check").fetchall(),
                [("ok",)]
            )
            self.assertEqual(
                db.execute("PRAGMA foreign_key_check").fetchall(),
                []
            )

            columns = {
                row[1] for row in db.execute(
                    "PRAGMA table_info(subscriptions)"
                )
            }

            self.assertTrue(
                {"language", "show_amounts"} <= columns
            )

            tables = {
                row[0] for row in db.execute(
                    "SELECT name FROM sqlite_master "
                    "WHERE type='table'"
                )
            }

            self.assertTrue(
                {"release_deployments", "release_outbox"} <= tables
            )
