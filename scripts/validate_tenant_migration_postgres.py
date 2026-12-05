"""Validate and apply the tenant migration on the named Neon test branch only.

This utility intentionally never falls back to DATABASE_URL or dotenv files.
Use --preflight for read-only database checks and --apply to snapshot the
verified test branch, apply the migration, and run post-migration assertions.
"""

from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import re
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import unquote

import requests
from sqlalchemy import inspect, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import IntegrityError

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))


EXPECTED_PROJECT_ID = "withered-math-13125306"
EXPECTED_TEST_BRANCH_NAME = "mt-hardening-pgtest-20261204"
EXPECTED_PRODUCTION_BRANCH_NAME = "production"
EXPECTED_INITIAL_REVISION = "a84d2f6c1e39"
TARGET_REVISION = "f8d3c91a6b27"
API_BASE = "https://console.neon.tech/api/v2"
SNAPSHOT_PREFIX = "mt-hardening-pgtest-20261204-pre-f8d3c91a6b27"
HASHED_TABLES = ("category", "product", "product_addon", "subscription", "payment")


class ValidationError(Exception):
    """A safe-to-report validation failure with no connection details."""


def _validated_revision(revision_rows: list[str]) -> str:
    if revision_rows == [EXPECTED_INITIAL_REVISION]:
        return EXPECTED_INITIAL_REVISION
    if revision_rows == [TARGET_REVISION]:
        return TARGET_REVISION
    raise ValidationError(
        f"Revisão Alembic inesperada. Encontradas: {revision_rows!r}; "
        f"esperadas: {[EXPECTED_INITIAL_REVISION, TARGET_REVISION]!r}."
    )


@dataclass(frozen=True)
class NeonTarget:
    project_id: str
    branch_id: str
    branch_name: str
    endpoint_id: str
    endpoint_host: str
    database_name: str
    role_name: str
    sqlalchemy_url: URL


def _required_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise ValidationError(f"Variável obrigatória ausente: {name}. Nenhuma conexão foi aberta.")
    return value


def _connection_url() -> URL:
    """Read only the dedicated PG-test URL. Never consult DATABASE_URL."""
    raw = _required_env("NEON_TEST_DATABASE_URL")
    try:
        url = make_url(raw)
    except Exception as exc:
        raise ValidationError("NEON_TEST_DATABASE_URL não é uma URL válida.") from exc

    if url.drivername in {"postgres", "postgresql"}:
        url = url.set(drivername="postgresql+psycopg")
    if url.drivername != "postgresql+psycopg":
        raise ValidationError("NEON_TEST_DATABASE_URL deve usar PostgreSQL com psycopg.")
    if not url.host or not url.database or not url.username:
        raise ValidationError("A URL de teste precisa identificar host, banco e usuário.")
    host = url.host.lower().rstrip(".")
    if not host.endswith(".neon.tech") or "-pooler." in host:
        raise ValidationError("Use o endpoint Neon direto da branch de teste, sem pooler.")
    if url.query.get("options"):
        raise ValidationError("A URL de teste contém opções de conexão não permitidas.")
    return url


def _endpoint_id_from_host(host: str) -> str:
    if not host.endswith(".neon.tech"):
        raise ValidationError("O host da URL não é um endpoint Neon reconhecido.")
    endpoint_id = host.split(".", 1)[0]
    if not re.fullmatch(r"ep-[a-z0-9-]+", endpoint_id):
        raise ValidationError("Não foi possível identificar o endpoint Neon pela URL.")
    return endpoint_id


def _api_get(path: str, api_key: str, params: dict | None = None) -> dict:
    try:
        response = requests.get(
            f"{API_BASE}{path}",
            headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
            params=params,
            timeout=20,
        )
    except requests.RequestException as exc:
        raise ValidationError("Falha ao consultar metadados Neon; operação interrompida.") from exc
    if not response.ok:
        raise ValidationError(
            f"A API Neon recusou a conferência de metadados (HTTP {response.status_code})."
        )
    try:
        data = response.json()
    except ValueError as exc:
        raise ValidationError("A API Neon retornou metadados inválidos.") from exc
    if not isinstance(data, dict):
        raise ValidationError("A API Neon retornou metadados inválidos.")
    return data


def _list_project_branches(project_id: str, api_key: str) -> list[dict]:
    branches: list[dict] = []
    cursor = None
    while True:
        params = {"limit": 100}
        if cursor:
            params["cursor"] = cursor
        data = _api_get(f"/projects/{project_id}/branches", api_key, params)
        page = data.get("branches")
        if not isinstance(page, list):
            raise ValidationError("Não foi possível conferir a lista de branches Neon.")
        branches.extend(item for item in page if isinstance(item, dict))
        pagination = data.get("pagination") or {}
        cursor = pagination.get("cursor") if isinstance(pagination, dict) else None
        if not cursor:
            return branches


def _api_verify_target(url: URL) -> NeonTarget:
    api_key = _required_env("NEON_API_KEY")
    branch_id = _required_env("NEON_TEST_BRANCH_ID")
    endpoint_id = _required_env("NEON_TEST_ENDPOINT_ID")
    database_name = _required_env("NEON_TEST_DATABASE_NAME")

    if url.database != database_name:
        raise ValidationError("O banco na URL não corresponde a NEON_TEST_DATABASE_NAME.")
    if _endpoint_id_from_host(url.host.lower().rstrip(".")) != endpoint_id:
        raise ValidationError("O endpoint da URL não corresponde a NEON_TEST_ENDPOINT_ID.")

    branches = _list_project_branches(EXPECTED_PROJECT_ID, api_key)
    target_matches = [branch for branch in branches if branch.get("id") == branch_id]
    production_matches = [
        branch for branch in branches
        if branch.get("name") == EXPECTED_PRODUCTION_BRANCH_NAME
    ]
    if len(target_matches) != 1 or len(production_matches) != 1:
        raise ValidationError("Projeto/branch alvo ou branch production não pôde ser identificado unicamente.")

    target = target_matches[0]
    production = production_matches[0]
    if target.get("project_id") != EXPECTED_PROJECT_ID:
        raise ValidationError("A branch de teste pertence a outro projeto.")
    if target.get("name") != EXPECTED_TEST_BRANCH_NAME:
        raise ValidationError("O ID informado não pertence à branch de teste esperada.")
    if target.get("id") == production.get("id") or target.get("primary") or target.get("default"):
        raise ValidationError("O alvo é production/default/primary; nenhuma conexão de banco foi aberta.")
    if target.get("current_state") not in {"ready", "active"}:
        raise ValidationError("A branch de teste não está pronta.")

    target_endpoints = _api_get(
        f"/projects/{EXPECTED_PROJECT_ID}/branches/{branch_id}/endpoints", api_key,
    ).get("endpoints")
    if not isinstance(target_endpoints, list):
        raise ValidationError("Não foi possível confirmar os endpoints da branch de teste.")
    endpoint_matches = [
        endpoint for endpoint in target_endpoints
        if isinstance(endpoint, dict)
        and endpoint.get("id") == endpoint_id
        and endpoint.get("project_id") == EXPECTED_PROJECT_ID
        and endpoint.get("branch_id") == branch_id
        and endpoint.get("type") == "read_write"
        and not endpoint.get("disabled", False)
        and str(endpoint.get("host", "")).lower().rstrip(".") == url.host.lower().rstrip(".")
    ]
    if len(endpoint_matches) != 1:
        raise ValidationError("Host/endpoint não corresponde à branch isolada segundo a API Neon.")

    prod_endpoints = _api_get(
        f"/projects/{EXPECTED_PROJECT_ID}/branches/{production['id']}/endpoints", api_key,
    ).get("endpoints")
    if not isinstance(prod_endpoints, list):
        raise ValidationError("Não foi possível excluir os endpoints de production da URL alvo.")
    production_hosts = {
        str(endpoint.get("host", "")).lower().rstrip(".")
        for endpoint in prod_endpoints if isinstance(endpoint, dict)
    }
    if url.host.lower().rstrip(".") in production_hosts:
        raise ValidationError("A URL aponta a um endpoint de production; operação interrompida.")

    databases = _api_get(
        f"/projects/{EXPECTED_PROJECT_ID}/branches/{branch_id}/databases", api_key,
    ).get("databases")
    if not isinstance(databases, list):
        raise ValidationError("Não foi possível confirmar o banco da branch de teste.")
    db_matches = [
        database for database in databases
        if isinstance(database, dict)
        and database.get("name") == database_name
        and database.get("branch_id") == branch_id
        and database.get("owner_name") == unquote(url.username)
    ]
    if len(db_matches) != 1:
        raise ValidationError("Banco/role da URL não correspondem aos metadados da branch Neon.")

    return NeonTarget(
        project_id=EXPECTED_PROJECT_ID,
        branch_id=branch_id,
        branch_name=EXPECTED_TEST_BRANCH_NAME,
        endpoint_id=endpoint_id,
        endpoint_host=url.host.lower().rstrip("."),
        database_name=database_name,
        role_name=unquote(url.username),
        sqlalchemy_url=url,
    )


def _create_snapshot(target: NeonTarget, api_key: str) -> str:
    """Create a copy-on-write child branch; never overwrite an existing one."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    snapshot_name = f"{SNAPSHOT_PREFIX}-{stamp}"
    try:
        response = requests.post(
            f"{API_BASE}/projects/{target.project_id}/branches",
            headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
            json={"branch": {"name": snapshot_name, "parent_id": target.branch_id}},
            timeout=30,
        )
    except requests.RequestException as exc:
        raise ValidationError("Falha ao criar snapshot da branch de teste; migration não executada.") from exc
    if not response.ok:
        raise ValidationError(
            f"Não foi possível criar snapshot (HTTP {response.status_code}); migration não executada."
        )
    try:
        branch = response.json().get("branch", {})
    except (ValueError, AttributeError) as exc:
        raise ValidationError("Resposta de snapshot inválida; migration não executada.") from exc
    if (
        branch.get("project_id") != target.project_id
        or branch.get("parent_id") != target.branch_id
        or branch.get("name") != snapshot_name
        or not branch.get("id")
    ):
        raise ValidationError("Snapshot não corresponde à branch de teste; migration não executada.")
    return str(branch["id"])


def _make_app(target: NeonTarget):
    # The test URL is injected via app config. DATABASE_URL is never read here.
    from app import create_app

    return create_app({
        "SQLALCHEMY_DATABASE_URI": target.sqlalchemy_url.render_as_string(hide_password=False),
        "SQLALCHEMY_ENGINE_OPTIONS": {
            "pool_pre_ping": True,
            "connect_args": {"connect_timeout": 10},
        },
        "SECRET_KEY": "postgres-tenant-validation-key-not-for-app-use",
        "VERCEL": False,
    })


def _read_database_state(connection) -> dict:
    connection.exec_driver_sql("SET TRANSACTION READ ONLY")
    identity = connection.execute(text(
        "SELECT current_database(), current_user, current_schema(), "
        "current_setting('transaction_read_only')"
    )).one()
    if identity[2] != "public" or identity[3] != "on":
        raise ValidationError("A conexão não está no schema public ou não está somente leitura.")
    revision_rows = connection.execute(text(
        "SELECT version_num FROM alembic_version"
    )).scalars().all()
    revision = _validated_revision(revision_rows)

    mismatch_counts = {
        "product/category": connection.execute(text(
            "SELECT count(*) FROM product p JOIN category c ON c.id=p.category_id "
            "WHERE p.restaurant_id<>c.restaurant_id"
        )).scalar_one(),
        "payment/subscription": connection.execute(text(
            "SELECT count(*) FROM payment p JOIN subscription s ON s.id=p.subscription_id "
            "WHERE p.restaurant_id<>s.restaurant_id"
        )).scalar_one(),
    }
    if any(mismatch_counts.values()):
        raise ValidationError("Foram encontrados vínculos entre restaurantes diferentes.")
    unvalidated_fks = connection.execute(text(
        "SELECT count(*) FROM pg_constraint "
        "WHERE contype='f' AND NOT convalidated "
        "AND connamespace='public'::regnamespace"
    )).scalar_one()
    if unvalidated_fks:
        raise ValidationError("Existem chaves estrangeiras PostgreSQL não validadas.")

    counts = {
        table: connection.execute(text(f"SELECT count(*) FROM public.{table}")).scalar_one()
        for table in HASHED_TABLES
    }
    hashes = {}
    for table in HASHED_TABLES:
        digest = hashlib.sha256()
        rows = connection.execute(text(
            f"SELECT row_to_json(t)::text FROM public.{table} AS t ORDER BY t.id"
        ))
        for row in rows:
            digest.update(row[0].encode("utf-8"))
            digest.update(b"\n")
        hashes[table] = digest.hexdigest()
    return {
        "database": identity[0],
        "role": identity[1],
        "revision": revision,
        "mismatches": mismatch_counts,
        "counts": counts,
        "hashes": hashes,
    }


def _verify_db_identity(target: NeonTarget, state: dict) -> None:
    if state["database"] != target.database_name:
        raise ValidationError("current_database() diverge do banco confirmado pela API Neon.")
    if state["role"] != target.role_name:
        raise ValidationError("current_user diverge da role confirmada pela API Neon.")


def _verify_migration(engine) -> None:
    with engine.connect() as connection:
        with connection.begin():
            connection.exec_driver_sql("SET TRANSACTION READ ONLY")
            inspector = inspect(connection)
            expected_fks = {
                "product": ("fk_product_restaurant_category", ["restaurant_id", "category_id"], "category", ["restaurant_id", "id"]),
                "payment": ("fk_payment_restaurant_subscription", ["restaurant_id", "subscription_id"], "subscription", ["restaurant_id", "id"]),
            }
            for table, (name, columns, referred_table, referred_columns) in expected_fks.items():
                matching = [fk for fk in inspector.get_foreign_keys(table) if fk.get("name") == name]
                if len(matching) != 1:
                    raise ValidationError(f"Constraint esperada ausente ou duplicada: {name}.")
                fk = matching[0]
                if (
                    fk.get("constrained_columns") != columns
                    or fk.get("referred_table") != referred_table
                    or fk.get("referred_columns") != referred_columns
                ):
                    raise ValidationError(f"Definição inesperada para a constraint {name}.")
            expected_indexes = {
                "category": "uq_category_restaurant_id_id",
                "subscription": "uq_subscription_restaurant_id_id",
            }
            for table, name in expected_indexes.items():
                matches = [index for index in inspector.get_indexes(table) if index.get("name") == name]
                if len(matches) != 1 or not matches[0].get("unique"):
                    raise ValidationError(f"Índice único esperado ausente ou inválido: {name}.")
                if matches[0].get("column_names") != ["restaurant_id", "id"]:
                    raise ValidationError(f"Colunas inesperadas no índice {name}.")
            revisions = connection.execute(text("SELECT version_num FROM alembic_version")).scalars().all()
            if revisions != [TARGET_REVISION]:
                raise ValidationError("A revisão Alembic final não corresponde à migration aplicada.")
            not_validated = connection.execute(text(
                "SELECT count(*) FROM pg_constraint "
                "WHERE conname IN ('fk_product_restaurant_category', "
                "'fk_payment_restaurant_subscription') AND NOT convalidated"
            )).scalar_one()
            if not_validated:
                raise ValidationError("Uma constraint da migration não está validada pelo PostgreSQL.")


def _expect_cross_tenant_insert_rejected(connection, statement, parameters, label: str) -> None:
    connection.exec_driver_sql("SAVEPOINT tenant_hardening_probe")
    rejected = False
    try:
        connection.execute(text(statement), parameters)
    except IntegrityError:
        rejected = True
        connection.exec_driver_sql("ROLLBACK TO SAVEPOINT tenant_hardening_probe")
    finally:
        connection.exec_driver_sql("RELEASE SAVEPOINT tenant_hardening_probe")
    if not rejected:
        raise ValidationError(f"PostgreSQL aceitou vínculo cruzado em {label}.")


def _verify_cross_tenant_rejection(engine) -> None:
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            connection.exec_driver_sql("SET TRANSACTION READ WRITE")
            categories = connection.execute(text(
                "SELECT restaurant_id, id FROM category "
                "GROUP BY restaurant_id, id ORDER BY restaurant_id, id"
            )).all()
            category_by_restaurant = {}
            for restaurant_id, category_id in categories:
                category_by_restaurant.setdefault(restaurant_id, category_id)
            if len(category_by_restaurant) < 2:
                raise ValidationError("Dados insuficientes para testar produto/categoria entre dois restaurantes.")
            restaurant_a, category_a = list(category_by_restaurant.items())[:2]
            _expect_cross_tenant_insert_rejected(
                connection,
                "INSERT INTO product "
                "(restaurant_id, category_id, name, description, price_cents, image_url, is_active, is_featured) "
                "VALUES (:restaurant_id, :category_id, :name, '', 1, '', true, false)",
                {
                    "restaurant_id": restaurant_a[0],
                    "category_id": category_a[1],
                    "name": f"__tenant_fk_probe_{os.getpid()}_{datetime.now(timezone.utc).timestamp()}"[:255],
                },
                "produto/categoria",
            )

            subscriptions = connection.execute(text(
                "SELECT restaurant_id, id FROM subscription "
                "GROUP BY restaurant_id, id ORDER BY restaurant_id, id"
            )).all()
            subscription_by_restaurant = {}
            for restaurant_id, subscription_id in subscriptions:
                subscription_by_restaurant.setdefault(restaurant_id, subscription_id)
            if len(subscription_by_restaurant) < 2:
                raise ValidationError("Dados insuficientes para testar pagamento/assinatura entre dois restaurantes.")
            payment_a, subscription_a = list(subscription_by_restaurant.items())[:2]
            _expect_cross_tenant_insert_rejected(
                connection,
                "INSERT INTO payment "
                "(provider_id, restaurant_id, subscription_id, amount_cents, currency, status) "
                "VALUES (:provider_id, :restaurant_id, :subscription_id, 1, 'BRL', 'tenant_probe')",
                {
                    "provider_id": f"tenant-probe-{os.getpid()}-{datetime.now(timezone.utc).timestamp()}"[:100],
                    "restaurant_id": payment_a[0],
                    "subscription_id": subscription_a[1],
                },
                "pagamento/assinatura",
            )
        finally:
            transaction.rollback()


def run(apply: bool) -> None:
    url = _connection_url()
    target = _api_verify_target(url)
    api_key = _required_env("NEON_API_KEY")

    app = _make_app(target)
    from flask_migrate import upgrade

    from app.extensions import db

    try:
        with app.app_context():
            engine = db.engine
            configured_url = engine.url
            if (
                configured_url.host != target.endpoint_host
                or configured_url.database != target.database_name
                or configured_url.drivername != "postgresql+psycopg"
            ):
                raise ValidationError("Engine Flask não corresponde ao endpoint Neon previamente verificado.")

            with engine.connect() as connection:
                with connection.begin():
                    before = _read_database_state(connection)
            _verify_db_identity(target, before)

            print(
                f"Alvo confirmado pela API Neon: projeto={target.project_id}, "
                f"branch={target.branch_name} ({target.branch_id}), "
                f"banco={target.database_name}, endpoint={target.endpoint_id}."
            )
            if before["revision"] == TARGET_REVISION:
                _verify_migration(engine)
                print(f"Revisão atual: {TARGET_REVISION}; vínculos divergentes: 0.")
                print("Auditoria somente leitura da migration aplicada concluída.")
                if apply:
                    print("A migration já está aplicada; nenhuma migration foi executada novamente.")
                return

            print(f"Revisão inicial: {before['revision']}; vínculos divergentes: 0.")
            if not apply:
                print("Preflight somente leitura concluído; migration não executada.")
                return

            snapshot_id = _create_snapshot(target, api_key)
            print(f"Snapshot da branch de teste criado e confirmado: {snapshot_id}.")

            # Re-check identity and revision immediately before DDL.
            target = _api_verify_target(url)
            with engine.connect() as connection:
                with connection.begin():
                    latest = _read_database_state(connection)
            _verify_db_identity(target, latest)
            if latest["revision"] != EXPECTED_INITIAL_REVISION:
                raise ValidationError("A revisão mudou após o preflight; migration cancelada.")

            upgrade(directory="migrations", revision=TARGET_REVISION)
            _verify_migration(engine)

            with engine.connect() as connection:
                with connection.begin():
                    after = _read_post_state(connection)
            if after["counts"] != before["counts"] or after["hashes"] != before["hashes"]:
                raise ValidationError("Os dados verificados mudaram durante a migration.")
            if any(after["mismatches"].values()):
                raise ValidationError("Surgiram vínculos entre restaurantes após a migration.")

            _verify_cross_tenant_rejection(engine)
            print(f"Migration validada: revisão {TARGET_REVISION}.")
            print("Constraints, índices, integridade e rejeição de vínculos cruzados aprovados.")
            print("Contagens e hashes das tabelas protegidas preservados.")
    finally:
        if "db" in locals():
            with app.app_context():
                db.engine.dispose()


def _read_post_state(connection) -> dict:
    # Post-migration equivalent of _read_database_state without requiring the old revision.
    connection.exec_driver_sql("SET TRANSACTION READ ONLY")
    identity = connection.execute(text(
        "SELECT current_database(), current_user, current_schema(), "
        "current_setting('transaction_read_only')"
    )).one()
    if identity[2] != "public" or identity[3] != "on":
        raise ValidationError("A conexão pós-migration não está em leitura somente.")
    counts = {
        table: connection.execute(text(f"SELECT count(*) FROM public.{table}")).scalar_one()
        for table in HASHED_TABLES
    }
    hashes = {}
    for table in HASHED_TABLES:
        digest = hashlib.sha256()
        rows = connection.execute(text(
            f"SELECT row_to_json(t)::text FROM public.{table} AS t ORDER BY t.id"
        ))
        for row in rows:
            digest.update(row[0].encode("utf-8"))
            digest.update(b"\n")
        hashes[table] = digest.hexdigest()
    mismatches = {
        "product/category": connection.execute(text(
            "SELECT count(*) FROM product p JOIN category c ON c.id=p.category_id "
            "WHERE p.restaurant_id<>c.restaurant_id"
        )).scalar_one(),
        "payment/subscription": connection.execute(text(
            "SELECT count(*) FROM payment p JOIN subscription s ON s.id=p.subscription_id "
            "WHERE p.restaurant_id<>s.restaurant_id"
        )).scalar_one(),
    }
    return {"counts": counts, "hashes": hashes, "mismatches": mismatches}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preflight", action="store_true", help="verify target and DB state read-only")
    mode.add_argument("--apply", action="store_true", help="snapshot, migrate, and verify the test branch")
    args = parser.parse_args(argv)
    try:
        run(apply=args.apply)
    except ValidationError as exc:
        print(f"ABORTADO: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        import traceback
        traceback.print_exc()
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
