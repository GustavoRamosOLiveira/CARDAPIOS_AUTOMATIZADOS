import importlib.util
import io
import unittest
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text


MIGRATION_PATH = Path(__file__).parents[1] / "migrations" / "versions" / "d8f2a6c19b40_product_sort_order.py"
SPEC = importlib.util.spec_from_file_location("product_sort_order_migration", MIGRATION_PATH)
MIGRATION = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MIGRATION)


class ProductOrderMigrationTestCase(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        with self.engine.begin() as connection:
            connection.execute(text("CREATE TABLE product (id INTEGER PRIMARY KEY, restaurant_id INTEGER, category_id INTEGER, name VARCHAR(255))"))
            connection.execute(text("INSERT INTO product VALUES (3, 1, 1, 'Terceiro'), (1, 1, 1, 'Primeiro'), (2, 1, 2, 'Outro grupo')"))

    def tearDown(self):
        self.engine.dispose()

    def _run(self, operation):
        with self.engine.connect() as connection, connection.begin():
            with Operations.context(MigrationContext.configure(connection)):
                operation()

    def test_upgrade_backfills_stable_order_and_downgrade_preserves_rows(self):
        self._run(MIGRATION.upgrade)
        with self.engine.connect() as connection:
            self.assertEqual(connection.execute(text("SELECT id, sort_order FROM product ORDER BY id")).all(), [(1, 1), (2, 2), (3, 3)])
        self._run(MIGRATION.downgrade)
        with self.engine.connect() as connection:
            self.assertNotIn("sort_order", {column["name"] for column in inspect(connection).get_columns("product")})
            self.assertEqual(connection.execute(text("SELECT count(*) FROM product")).scalar_one(), 3)

    def test_postgresql_upgrade_ddl_compiles(self):
        output = io.StringIO()
        context = MigrationContext.configure(dialect_name="postgresql", opts={"as_sql": True, "output_buffer": output})
        with Operations.context(context):
            MIGRATION.upgrade()
        self.assertIn("ALTER TABLE product ADD COLUMN sort_order INTEGER DEFAULT '0' NOT NULL", output.getvalue())


if __name__ == "__main__":
    unittest.main()
