import importlib.util
import io
import unittest
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, event, inspect, text


MIGRATION_PATH = Path(__file__).parents[1] / "migrations" / "versions" / "c42e7a19b603_combos_addon_groups_and_availability.py"
SPEC = importlib.util.spec_from_file_location("combos_migration", MIGRATION_PATH)
MIGRATION = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MIGRATION)


class CombosMigrationTestCase(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")

        @event.listens_for(self.engine, "connect")
        def enable_foreign_keys(connection, _record):
            connection.execute("PRAGMA foreign_keys=ON")

        with self.engine.begin() as connection:
            connection.execute(text("CREATE TABLE restaurant (id INTEGER PRIMARY KEY)"))
            connection.execute(text("CREATE TABLE category (id INTEGER PRIMARY KEY, restaurant_id INTEGER NOT NULL, name VARCHAR(80), FOREIGN KEY(restaurant_id) REFERENCES restaurant(id))"))
            connection.execute(text("CREATE UNIQUE INDEX uq_category_restaurant_id_id ON category (restaurant_id, id)"))
            connection.execute(text("CREATE TABLE product (id INTEGER PRIMARY KEY, restaurant_id INTEGER NOT NULL, category_id INTEGER NOT NULL, name VARCHAR(255), FOREIGN KEY(restaurant_id) REFERENCES restaurant(id), FOREIGN KEY(category_id) REFERENCES category(id))"))
            connection.execute(text("CREATE TABLE product_addon (id INTEGER PRIMARY KEY, product_id INTEGER NOT NULL, name VARCHAR(80) NOT NULL, price_cents INTEGER NOT NULL, is_active BOOLEAN NOT NULL, FOREIGN KEY(product_id) REFERENCES product(id))"))
            connection.execute(text("CREATE INDEX ix_product_addon_product_id ON product_addon (product_id)"))
            connection.execute(text("INSERT INTO restaurant VALUES (1)"))
            connection.execute(text("INSERT INTO category VALUES (1, 1, 'Lanches')"))
            connection.execute(text("INSERT INTO product VALUES (1, 1, 1, 'Hambúrguer')"))
            connection.execute(text("INSERT INTO product_addon VALUES (1, 1, 'Queijo', 200, 1)"))

    def tearDown(self):
        self.engine.dispose()

    def _run(self, operation):
        with self.engine.connect() as connection:
            connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
            connection.commit()
            with connection.begin(), Operations.context(MigrationContext.configure(connection)):
                operation()
            connection.exec_driver_sql("PRAGMA foreign_keys=ON")
            violations = connection.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
            connection.commit()
        self.assertEqual(violations, [])

    def test_sqlite_upgrade_and_downgrade_preserve_legacy_addons(self):
        self._run(MIGRATION.upgrade)
        inspector = inspect(self.engine)
        self.assertIn("is_available", {column["name"] for column in inspector.get_columns("product")})
        with self.engine.begin() as connection:
            self.assertEqual(connection.execute(text("SELECT is_available FROM product WHERE id=1")).scalar_one(), 1)
            self.assertEqual(connection.execute(text("SELECT name, price_cents FROM product_addon WHERE id=1")).one(), ("Queijo", 200))
            connection.execute(text("INSERT INTO addon_group (id, restaurant_id, name, min_choices, max_choices) VALUES (1, 1, 'Extras', 0, 1)"))
            connection.execute(text("INSERT INTO product_addon (id, product_id, group_id, name, price_cents, is_active) VALUES (2, NULL, 1, 'Bacon', 300, 1)"))
        self._run(MIGRATION.downgrade)
        with self.engine.connect() as connection:
            self.assertEqual(connection.execute(text("SELECT count(*) FROM product_addon")).scalar_one(), 1)
            self.assertEqual(connection.execute(text("SELECT name FROM product_addon WHERE id=1")).scalar_one(), "Queijo")
            self.assertNotIn("is_available", {column["name"] for column in inspect(connection).get_columns("product")})

    def test_postgresql_upgrade_ddl_compiles(self):
        output = io.StringIO()
        context = MigrationContext.configure(dialect_name="postgresql", opts={"as_sql": True, "output_buffer": output})
        with Operations.context(context):
            MIGRATION.upgrade()
        ddl = output.getvalue()
        self.assertIn("CREATE TABLE addon_group", ddl)
        self.assertIn("CREATE TABLE combo_item", ddl)
        self.assertIn("ALTER TABLE product ADD COLUMN is_available BOOLEAN DEFAULT true NOT NULL", ddl)


if __name__ == "__main__":
    unittest.main()
