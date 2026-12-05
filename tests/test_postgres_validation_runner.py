import os
import unittest
from unittest.mock import patch

from scripts import validate_tenant_migration_postgres as runner


class PostgresValidationRunnerConfigurationTests(unittest.TestCase):
    def test_accepts_only_known_initial_and_target_revisions(self):
        self.assertEqual(
            runner._validated_revision([runner.EXPECTED_INITIAL_REVISION]),
            runner.EXPECTED_INITIAL_REVISION,
        )
        self.assertEqual(
            runner._validated_revision([runner.TARGET_REVISION]),
            runner.TARGET_REVISION,
        )

    def test_rejects_unexpected_or_multiple_revisions(self):
        for revisions in (["unknown"], [runner.EXPECTED_INITIAL_REVISION, runner.TARGET_REVISION]):
            with self.subTest(revisions=revisions):
                with self.assertRaisesRegex(runner.ValidationError, "Revisão Alembic inesperada"):
                    runner._validated_revision(revisions)

    def test_does_not_fall_back_to_database_url(self):
        with patch.dict(os.environ, {"DATABASE_URL": "postgresql://production.invalid/db"}, clear=True):
            with self.assertRaisesRegex(runner.ValidationError, "NEON_TEST_DATABASE_URL"):
                runner._connection_url()

    def test_rejects_non_postgresql_test_url(self):
        with patch.dict(os.environ, {"NEON_TEST_DATABASE_URL": "sqlite:///test.db"}, clear=True):
            with self.assertRaisesRegex(runner.ValidationError, "PostgreSQL"):
                runner._connection_url()

    def test_rejects_neon_pooler_endpoint(self):
        url = "postgresql://user:secret@ep-test-pooler.us-east-2.aws.neon.tech/db"
        with patch.dict(os.environ, {"NEON_TEST_DATABASE_URL": url}, clear=True):
            with self.assertRaisesRegex(runner.ValidationError, "sem pooler"):
                runner._connection_url()

    def test_accepts_only_explicit_direct_test_url_without_printing_credentials(self):
        url = "postgresql://user:secret@ep-test.us-east-2.aws.neon.tech/db"
        with patch.dict(os.environ, {"NEON_TEST_DATABASE_URL": url}, clear=True):
            parsed = runner._connection_url()
        self.assertEqual(parsed.drivername, "postgresql+psycopg")
        self.assertEqual(parsed.host, "ep-test.us-east-2.aws.neon.tech")
        self.assertNotIn("secret", repr(parsed))


if __name__ == "__main__":
    unittest.main()
