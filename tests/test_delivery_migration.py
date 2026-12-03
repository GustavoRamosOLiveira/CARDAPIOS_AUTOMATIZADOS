import importlib.util
import io
import unittest
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError


MIGRATION_PATH = (
    Path(__file__).parents[1]
    / "migrations"
    / "versions"
    / "c6e2a1b9d407_delivery_city_neighborhood_rates.py"
)
SPEC = importlib.util.spec_from_file_location("delivery_rates_migration", MIGRATION_PATH)
MIGRATION = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MIGRATION)


class DeliveryRatesMigrationTestCase(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        with self.engine.begin() as connection:
            connection.execute(text(
                "CREATE TABLE restaurant (id INTEGER PRIMARY KEY)",
            ))
            connection.execute(text(
                'CREATE TABLE "order" (id INTEGER PRIMARY KEY, delivery_fee_cents INTEGER NOT NULL)',
            ))
            connection.execute(text(
                'INSERT INTO "order" (id, delivery_fee_cents) VALUES (1, 750)',
            ))

    def tearDown(self):
        self.engine.dispose()

    def test_sqlite_upgrade_preserves_orders_and_enforces_nonnegative_fees(self):
        with self.engine.begin() as connection:
            context = MigrationContext.configure(connection)
            with Operations.context(context):
                MIGRATION.upgrade()

        inspector = inspect(self.engine)
        self.assertTrue(inspector.has_table("delivery_city"))
        self.assertTrue(inspector.has_table("delivery_neighborhood"))
        self.assertEqual(
            {column["name"] for column in inspector.get_columns("order")},
            {"id", "delivery_fee_cents", "delivery_city", "delivery_neighborhood"},
        )
        self.assertEqual(
            inspector.get_foreign_keys("delivery_city")[0]["referred_table"],
            "restaurant",
        )
        self.assertEqual(
            inspector.get_foreign_keys("delivery_neighborhood")[0]["referred_table"],
            "delivery_city",
        )
        self.assertIn(
            "ix_delivery_city_restaurant_id",
            {index["name"] for index in inspector.get_indexes("delivery_city")},
        )
        self.assertIn(
            "ix_delivery_neighborhood_city_id",
            {index["name"] for index in inspector.get_indexes("delivery_neighborhood")},
        )
        with self.engine.connect() as connection:
            order = connection.execute(text(
                'SELECT delivery_fee_cents, delivery_city FROM "order" WHERE id = 1',
            )).one()
        self.assertEqual(order.delivery_fee_cents, 750)
        self.assertIsNone(order.delivery_city)

        with self.assertRaises(IntegrityError):
            with self.engine.begin() as connection:
                connection.execute(text(
                    "INSERT INTO delivery_city (id, restaurant_id, name, default_fee_cents) "
                    "VALUES (1, 1, 'Cidade', -1)",
                ))

        with self.engine.begin() as connection:
            connection.execute(text(
                "INSERT INTO delivery_city (id, restaurant_id, name, default_fee_cents) "
                "VALUES (1, 1, 'Cidade', 0)",
            ))
        with self.assertRaises(IntegrityError):
            with self.engine.begin() as connection:
                connection.execute(text(
                    "INSERT INTO delivery_neighborhood (id, city_id, name, fee_cents) "
                    "VALUES (1, 1, 'Bairro', -1)",
                ))

    def test_postgresql_migration_ddl_compiles_without_a_database_connection(self):
        output = io.StringIO()
        context = MigrationContext.configure(
            dialect_name="postgresql",
            opts={"as_sql": True, "output_buffer": output},
        )
        with Operations.context(context):
            MIGRATION.upgrade()

        ddl = output.getvalue()
        self.assertIn("CREATE TABLE delivery_city", ddl)
        self.assertIn("CREATE TABLE delivery_neighborhood", ddl)
        self.assertIn("CREATE INDEX ix_delivery_city_restaurant_id", ddl)
        self.assertIn("CREATE INDEX ix_delivery_neighborhood_city_id", ddl)
        self.assertIn('ALTER TABLE "order" ADD COLUMN delivery_city VARCHAR(100)', ddl)
        self.assertIn("ON DELETE CASCADE", ddl)
        self.assertIn("CHECK (default_fee_cents >= 0)", ddl)
