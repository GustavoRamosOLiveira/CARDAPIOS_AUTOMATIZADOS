import importlib.util
import io
import unittest
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.exc import IntegrityError


MIGRATION_PATH = (
    Path(__file__).parents[1]
    / "migrations"
    / "versions"
    / "f8d3c91a6b27_tenant_integrity_constraints.py"
)
SPEC = importlib.util.spec_from_file_location(
    "tenant_integrity_migration",
    MIGRATION_PATH,
)
MIGRATION = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MIGRATION)


class TenantIntegrityMigrationTestCase(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")

        @event.listens_for(self.engine, "connect")
        def enable_foreign_keys(connection, _record):
            connection.execute("PRAGMA foreign_keys=ON")

        with self.engine.begin() as connection:
            connection.execute(text(
                "CREATE TABLE restaurant (id INTEGER PRIMARY KEY)",
            ))
            connection.execute(text(
                "CREATE TABLE category ("
                "id INTEGER PRIMARY KEY, restaurant_id INTEGER NOT NULL, "
                "name VARCHAR(80) NOT NULL, "
                "FOREIGN KEY(restaurant_id) REFERENCES restaurant(id), "
                "UNIQUE(restaurant_id, name))",
            ))
            connection.execute(text(
                "CREATE TABLE product ("
                "id INTEGER PRIMARY KEY, restaurant_id INTEGER NOT NULL, "
                "category_id INTEGER NOT NULL, name VARCHAR(255) NOT NULL, "
                "FOREIGN KEY(restaurant_id) REFERENCES restaurant(id), "
                "FOREIGN KEY(category_id) REFERENCES category(id))",
            ))
            connection.execute(text(
                "CREATE TABLE product_addon ("
                "id INTEGER PRIMARY KEY, product_id INTEGER NOT NULL, "
                "name VARCHAR(80) NOT NULL, "
                "FOREIGN KEY(product_id) REFERENCES product(id))",
            ))
            connection.execute(text(
                "CREATE TABLE subscription ("
                "id INTEGER PRIMARY KEY, restaurant_id INTEGER NOT NULL, "
                "plan_id INTEGER NOT NULL, amount_cents INTEGER NOT NULL, "
                "provider_id VARCHAR(100), status VARCHAR(30) NOT NULL, "
                "checkout_url VARCHAR(1000), external_reference VARCHAR(120) NOT NULL, "
                "updated_at DATETIME NOT NULL, created_at DATETIME NOT NULL, "
                "FOREIGN KEY(restaurant_id) REFERENCES restaurant(id))",
            ))
            connection.execute(text(
                "CREATE TABLE payment ("
                "id INTEGER PRIMARY KEY, provider_id VARCHAR(100) NOT NULL, "
                "restaurant_id INTEGER NOT NULL, subscription_id INTEGER, "
                "amount_cents INTEGER NOT NULL, currency VARCHAR(8) NOT NULL, "
                "status VARCHAR(30) NOT NULL, approved_at DATETIME, "
                "created_at DATETIME NOT NULL, "
                "FOREIGN KEY(restaurant_id) REFERENCES restaurant(id), "
                "FOREIGN KEY(subscription_id) REFERENCES subscription(id))",
            ))
            connection.execute(text("INSERT INTO restaurant (id) VALUES (1), (2)"))
            connection.execute(text(
                "INSERT INTO category (id, restaurant_id, name) "
                "VALUES (1, 1, 'A'), (2, 2, 'B')",
            ))
            connection.execute(text(
                "INSERT INTO product (id, restaurant_id, category_id, name) "
                "VALUES (1, 1, 1, 'Produto A')",
            ))
            connection.execute(text(
                "INSERT INTO product_addon (id, product_id, name) "
                "VALUES (1, 1, 'Adicional A')",
            ))
            connection.execute(text(
                "INSERT INTO subscription "
                "(id, restaurant_id, plan_id, amount_cents, status, "
                "external_reference, updated_at, created_at) "
                "VALUES (1, 1, 1, 1000, 'authorized', 'ref-a', "
                "'2026-01-01', '2026-01-01')",
            ))
            connection.execute(text(
                "INSERT INTO payment "
                "(id, provider_id, restaurant_id, subscription_id, amount_cents, "
                "currency, status, created_at) "
                "VALUES (1, 'payment-a', 1, 1, 1000, 'BRL', 'approved', "
                "'2026-01-01')",
            ))

    def tearDown(self):
        self.engine.dispose()

    def _upgrade(self):
        with self.engine.connect() as connection:
            connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
            connection.commit()
            with connection.begin():
                with Operations.context(MigrationContext.configure(connection)):
                    MIGRATION.upgrade()
            violations = connection.exec_driver_sql(
                "PRAGMA foreign_key_check",
            ).fetchall()
            connection.exec_driver_sql("PRAGMA foreign_keys=ON")
            connection.commit()
        self.assertEqual(violations, [])

    def test_sqlite_upgrade_preserves_rows_and_enforces_tenant_foreign_keys(self):
        self._upgrade()

        inspector = inspect(self.engine)
        product_fks = inspector.get_foreign_keys("product")
        payment_fks = inspector.get_foreign_keys("payment")
        self.assertIn(
            "fk_product_restaurant_category",
            {foreign_key["name"] for foreign_key in product_fks},
        )
        self.assertIn(
            "fk_payment_restaurant_subscription",
            {foreign_key["name"] for foreign_key in payment_fks},
        )
        with self.engine.begin() as connection:
            self.assertEqual(
                connection.execute(text("SELECT count(*) FROM product")).scalar_one(),
                1,
            )
            self.assertEqual(
                connection.execute(text("SELECT count(*) FROM product_addon")).scalar_one(),
                1,
            )
            with self.assertRaises(IntegrityError):
                connection.execute(text(
                    "INSERT INTO product (id, restaurant_id, category_id, name) "
                    "VALUES (2, 1, 2, 'Invasão')",
                ))
            with self.assertRaises(IntegrityError):
                connection.execute(text(
                    "INSERT INTO payment "
                    "(id, provider_id, restaurant_id, subscription_id, amount_cents, "
                    "currency, status, created_at) "
                    "VALUES (2, 'payment-bad', 2, 1, 1000, 'BRL', 'approved', "
                    "'2026-01-01')",
                ))

    def test_sqlite_upgrade_refuses_existing_mismatch_without_deleting_rows(self):
        with self.engine.begin() as connection:
            connection.execute(text(
                "INSERT INTO product (id, restaurant_id, category_id, name) "
                "VALUES (2, 1, 2, 'Inconsistente')",
            ))

        with self.engine.connect() as connection:
            connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
            connection.commit()
            with self.assertRaisesRegex(RuntimeError, "inconsistentes"):
                with Operations.context(MigrationContext.configure(connection)):
                    MIGRATION.upgrade()
            connection.rollback()

        with self.engine.connect() as connection:
            self.assertEqual(
                connection.execute(text("SELECT count(*) FROM product")).scalar_one(),
                2,
            )
            self.assertEqual(
                inspect(connection).get_indexes("category"),
                [],
            )

    def test_postgresql_upgrade_ddl_compiles_without_a_database_connection(self):
        output = io.StringIO()
        context = MigrationContext.configure(
            dialect_name="postgresql",
            opts={"as_sql": True, "output_buffer": output},
        )
        with Operations.context(context):
            MIGRATION.upgrade()

        ddl = output.getvalue()
        self.assertIn("CREATE UNIQUE INDEX uq_category_restaurant_id_id", ddl)
        self.assertIn("FOREIGN KEY(restaurant_id, category_id)", ddl)
        self.assertIn("FOREIGN KEY(restaurant_id, subscription_id)", ddl)


if __name__ == "__main__":
    unittest.main()
