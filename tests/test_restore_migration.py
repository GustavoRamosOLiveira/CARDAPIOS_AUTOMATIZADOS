import importlib.util
import io
import unittest
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text


MIGRATION_PATH = (
    Path(__file__).parents[1]
    / "migrations"
    / "versions"
    / "a84d2f6c1e39_restore_login_rate_and_audit_scope.py"
)
SPEC = importlib.util.spec_from_file_location("restore_login_rate_migration", MIGRATION_PATH)
MIGRATION = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MIGRATION)


class RestoreMigrationTestCase(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        with self.engine.begin() as connection:
            connection.execute(text(
                "CREATE TABLE restaurant (id INTEGER PRIMARY KEY)",
            ))
            connection.execute(text(
                "CREATE TABLE audit_log (id INTEGER PRIMARY KEY, action VARCHAR(100) NOT NULL)",
            ))
            connection.execute(text(
                "INSERT INTO restaurant (id) VALUES (1)",
            ))
            connection.execute(text(
                "INSERT INTO audit_log (id, action) VALUES (1, 'existing.audit')",
            ))

    def tearDown(self):
        self.engine.dispose()

    def test_sqlite_upgrade_preserves_audit_rows_and_adds_login_limits(self):
        with self.engine.begin() as connection:
            with Operations.context(MigrationContext.configure(connection)):
                MIGRATION.upgrade()

        inspector = inspect(self.engine)
        self.assertTrue(inspector.has_table("login_rate_limit"))
        self.assertIn(
            "restaurant_id",
            {column["name"] for column in inspector.get_columns("audit_log")},
        )
        self.assertIn(
            "ix_audit_log_restaurant_id",
            {index["name"] for index in inspector.get_indexes("audit_log")},
        )
        self.assertIn(
            "ix_login_rate_limit_window_started_at",
            {index["name"] for index in inspector.get_indexes("login_rate_limit")},
        )
        self.assertEqual(
            inspector.get_foreign_keys("audit_log")[0]["referred_table"],
            "restaurant",
        )
        with self.engine.connect() as connection:
            audit = connection.execute(text(
                "SELECT id, action, restaurant_id FROM audit_log WHERE id = 1",
            )).one()
        self.assertEqual(tuple(audit), (1, "existing.audit", None))

    def test_postgresql_upgrade_ddl_compiles_without_a_database_connection(self):
        output = io.StringIO()
        context = MigrationContext.configure(
            dialect_name="postgresql",
            opts={"as_sql": True, "output_buffer": output},
        )
        with Operations.context(context):
            MIGRATION.upgrade()

        ddl = output.getvalue()
        self.assertIn("CREATE TABLE login_rate_limit", ddl)
        self.assertIn("CREATE INDEX ix_login_rate_limit_window_started_at", ddl)
        self.assertIn("ALTER TABLE audit_log ADD COLUMN restaurant_id INTEGER", ddl)
        self.assertIn("FOREIGN KEY(restaurant_id) REFERENCES restaurant (id)", ddl)
        self.assertIn("CREATE INDEX ix_audit_log_restaurant_id", ddl)


if __name__ == "__main__":
    unittest.main()
