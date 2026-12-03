import hashlib
import hmac
import json
import re
import time
import uuid
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from urllib.parse import quote, urlparse

import requests
from flask import Blueprint, abort, current_app, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy.exc import IntegrityError, OperationalError

from .extensions import csrf, db
from .models import Payment, Plan, Subscription, WebhookEvent
from .mercadopago_config import MercadoPagoConfigurationError, resolve_mercadopago_credentials
from .permissions import require_restaurant

bp = Blueprint("billing", __name__)
API = "https://api.mercadopago.com"
OPEN_SUBSCRIPTION_STATUSES = ("pending", "authorized", "paused")
WEBHOOK_SIGNATURE_TOLERANCE_SECONDS = 300
PAYMENT_STATUS_RANK = {
    "pending": 0,
    "in_process": 0,
    "authorized": 0,
    "rejected": 1,
    "cancelled": 2,
    "approved": 3,
    "in_mediation": 4,
    "refunded": 5,
    "charged_back": 6,
}
SUBSCRIPTION_STATUSES = {"pending", "authorized", "paused", "cancelled"}


@bp.get("/")
@require_restaurant
def plans():
    plans = sorted(
        Plan.query.filter_by(is_active=True).all(),
        key=lambda plan: (
            plan.official_price_cents is None,
            plan.official_price_cents or 0,
        ),
    )
    return render_template("billing.html", plans=plans, restaurant=current_user.restaurant)


@bp.post("/checkout")
@require_restaurant
def checkout():
    try:
        token, _ = resolve_mercadopago_credentials(current_app.config)
    except MercadoPagoConfigurationError:
        current_app.logger.error("Checkout Mercado Pago desativado por configuração de ambiente inválida.")
        flash("Cobrança indisponível: configure o ambiente e as credenciais correspondentes.", "error")
        return redirect(url_for("billing.plans"))
    restaurant = current_user.restaurant
    plan = Plan.query.filter_by(slug=request.form.get("plan"), is_active=True).first()
    if not plan or plan.official_price_cents is None:
        abort(400)
    subscription = Subscription.query.filter(
        Subscription.restaurant_id == restaurant.id,
        Subscription.status.in_(OPEN_SUBSCRIPTION_STATUSES),
    ).order_by(Subscription.created_at.desc()).first()
    if subscription and (
        subscription.status != "pending" or subscription.plan_id != plan.id
    ):
        return jsonify(
            error=(
                "Já existe uma assinatura pendente ou ativa para este restaurante. "
                "Cancele a assinatura anterior no Mercado Pago e aguarde a confirmação "
                "antes de contratar outro plano."
            )
        ), 409
    if subscription and subscription.provider_id:
        if _is_mercadopago_url(subscription.checkout_url):
            return redirect(subscription.checkout_url, code=303)
        return jsonify(error="Checkout criado sem um link válido. Contate o suporte antes de tentar novamente."), 502
    if not subscription:
        subscription = Subscription(
            restaurant_id=restaurant.id, plan_id=plan.id, status="pending",
            amount_cents=plan.official_price_cents, external_reference=str(uuid.uuid4()),
        )
        db.session.add(subscription)
        try:
            db.session.commit()
        except (IntegrityError, OperationalError):
            db.session.rollback()
            subscription = Subscription.query.filter(
                Subscription.restaurant_id == restaurant.id,
                Subscription.status.in_(OPEN_SUBSCRIPTION_STATUSES),
            ).order_by(Subscription.created_at.desc()).first()
            if not subscription or subscription.status != "pending" or subscription.plan_id != plan.id:
                current_app.logger.warning(
                    "Checkout concorrente não pôde reutilizar uma assinatura existente."
                )
                return jsonify(error="Não foi possível iniciar o checkout com segurança. Tente novamente."), 409
    external_reference = subscription.external_reference
    payload = {
        "reason": f"{plan.name} - {restaurant.name}",
        "external_reference": external_reference,
        "payer_email": current_user.email,
        "back_url": f"{current_app.config['APP_BASE_URL']}{url_for('billing.returned')}",
        "auto_recurring": {
            "frequency": 1, "frequency_type": "months",
            "transaction_amount": subscription.amount_cents / 100, "currency_id": "BRL",
        },
        "status": "pending",
    }
    try:
        response = requests.post(
            f"{API}/preapproval", json=payload,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json",
                     "X-Idempotency-Key": external_reference},
            timeout=15,
        )
        response.raise_for_status()
        result = response.json()
    except (requests.RequestException, ValueError):
        current_app.logger.exception("Falha ao criar assinatura no Mercado Pago")
        return jsonify(error="Não foi possível iniciar o checkout no Mercado Pago. Tente novamente."), 502
    provider_id = result.get("id") if isinstance(result, dict) else None
    if (
        isinstance(provider_id, bool)
        or not isinstance(provider_id, (str, int))
        or not str(provider_id)
        or len(str(provider_id)) > 100
    ):
        current_app.logger.error("Resposta sem ID ao criar assinatura no Mercado Pago")
        return jsonify(error="O Mercado Pago retornou uma resposta incompleta. Tente novamente."), 502
    subscription.provider_id = str(provider_id)
    subscription.checkout_url = result.get("init_point")
    if not _is_mercadopago_url(subscription.checkout_url):
        subscription.checkout_url = None
        current_app.logger.error("URL de checkout inválida retornada pelo Mercado Pago: %s", subscription.provider_id)
        db.session.commit()
        return jsonify(error="O Mercado Pago retornou um link de checkout inválido."), 502
    db.session.commit()
    return redirect(subscription.checkout_url, code=303)


@bp.get("/retorno")
@require_restaurant
def returned():
    flash("Retorno recebido. O acesso só muda após confirmação autenticada do Mercado Pago.", "info")
    return redirect(url_for("billing.plans"))


def valid_signature(request_data, secret):
    signature = request_data.headers.get("x-signature", "")
    request_id = request_data.headers.get("x-request-id", "")
    data_id = str((request_data.args.get("data.id") or "").lower())
    fields = {
        key.strip(): value.strip()
        for part in signature.split(",")
        if "=" in part
        for key, value in [part.split("=", 1)]
    }
    timestamp, received = fields.get("ts"), fields.get("v1")
    if not secret or not request_id or not data_id or not timestamp or not received:
        return False
    if not re.fullmatch(r"[0-9]+", timestamp):
        return False
    try:
        timestamp_seconds = int(timestamp)
    except ValueError:
        return False
    # Mercado Pago's documented ts example is Unix epoch seconds. Allow five
    # minutes for clock skew and delivery latency; keep the server clock synced.
    if abs(time.time() - timestamp_seconds) > WEBHOOK_SIGNATURE_TOLERANCE_SECONDS:
        return False
    manifest = f"id:{data_id};request-id:{request_id};ts:{timestamp};"
    expected = hmac.new(secret.encode(), manifest.encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, received)


def fetch_provider_resource(resource, token):
    response = requests.get(
        f"{API}/{resource}", headers={"Authorization": f"Bearer {token}"}, timeout=15,
    )
    response.raise_for_status()
    return response.json()


@bp.post("/webhook")
@csrf.exempt
def webhook():
    try:
        token, secret = resolve_mercadopago_credentials(current_app.config)
    except MercadoPagoConfigurationError:
        current_app.logger.error("Webhook Mercado Pago desativado por configuração de ambiente inválida.")
        abort(503)
    if not valid_signature(request, secret):
        current_app.logger.warning("Assinatura inválida em webhook do Mercado Pago")
        abort(401)
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        abort(400)
    event_type = payload.get("type") or request.args.get("type")
    if not isinstance(event_type, str) or not event_type.strip():
        abort(400)
    event_type = event_type[:80]
    signed_resource_id = str(request.args.get("data.id") or "").lower()
    body = payload.get("data")
    if body is not None and not isinstance(body, dict):
        abort(400)
    body_resource_id = str((body or {}).get("id") or "").lower()
    if not signed_resource_id or (body_resource_id and body_resource_id != signed_resource_id):
        abort(400)
    resource_id = signed_resource_id
    if len(resource_id) > 100 or not re.fullmatch(r"[a-z0-9_-]+", resource_id):
        abort(400)
    action = str(payload.get("action", ""))[:80]
    event_key = f"{event_type}:{resource_id}:{action}"[:180]
    if WebhookEvent.query.filter_by(event_key=event_key).first():
        return jsonify(received=True, duplicate=True), 200
    try:
        if event_type in ("subscription_preapproval", "preapproval"):
            provider = fetch_provider_resource(f"preapproval/{resource_id}", token)
            if not isinstance(provider, dict) or str(provider.get("id", "")).lower() != resource_id:
                raise ValueError("Resposta inválida ao consultar assinatura no Mercado Pago.")
            external_reference = provider.get("external_reference")
            if not isinstance(external_reference, str) or not external_reference:
                raise ValueError("Resposta de assinatura sem referência externa.")
            subscription = Subscription.query.filter_by(external_reference=external_reference).first()
            if subscription:
                if subscription.provider_id and subscription.provider_id != str(provider.get("id")):
                    abort(400)
                provider_status = provider.get("status")
                if not isinstance(provider_status, str) or provider_status not in SUBSCRIPTION_STATUSES:
                    raise ValueError("Status de assinatura inválido retornado pelo Mercado Pago.")
                if subscription.status == "cancelled" and provider_status != "cancelled":
                    current_app.logger.warning(
                        "Estado antigo de assinatura ignorado após cancelamento confirmado: %s",
                        resource_id,
                    )
                else:
                    subscription.provider_id = str(provider["id"])
                    subscription.status = provider_status
                    recurring = provider.get("auto_recurring")
                    if not isinstance(recurring, dict):
                        recurring = {}
                    provider_amount = recurring.get("transaction_amount")
                    if (
                        provider_amount is None
                        or _amount_to_cents(provider_amount) != subscription.amount_cents
                        or recurring.get("currency_id") != "BRL"
                        or recurring.get("frequency") != 1
                        or recurring.get("frequency_type") != "months"
                    ):
                        subscription.status = (
                            "paused" if provider_status in OPEN_SUBSCRIPTION_STATUSES
                            else "amount_mismatch"
                        )
                        current_app.logger.error("Assinatura Mercado Pago não corresponde ao plano: %s", provider["id"])
                    subscription.updated_at = datetime.now(timezone.utc)
                    if subscription.status == "authorized":
                        subscription.restaurant.plan_id = subscription.plan_id
        elif event_type in ("payment", "payment.created", "payment.updated"):
            provider = fetch_provider_resource(f"v1/payments/{resource_id}", token)
            if not isinstance(provider, dict) or str(provider.get("id", "")).lower() != resource_id:
                raise ValueError("Resposta inválida ao consultar pagamento no Mercado Pago.")
            reference = provider.get("external_reference")
            provider_subscription = provider.get("preapproval_id")
            if reference is not None and not isinstance(reference, str):
                raise ValueError("Referência inválida no pagamento retornado pelo Mercado Pago.")
            if provider_subscription is not None and not isinstance(provider_subscription, (str, int)):
                raise ValueError("Assinatura inválida no pagamento retornado pelo Mercado Pago.")
            if not reference and not provider_subscription:
                raise ValueError("Resposta de pagamento sem referência à assinatura.")
            subscription = Subscription.query.filter_by(
                provider_id=str(provider_subscription),
            ).first() if provider_subscription else None
            if subscription and reference and reference != subscription.external_reference:
                abort(400)
            if not subscription and reference:
                subscription = Subscription.query.filter_by(external_reference=reference).first()
            if subscription:
                if not provider.get("id") or not isinstance(provider.get("status"), str):
                    raise ValueError("Resposta incompleta ao consultar pagamento no Mercado Pago.")
                amount = _amount_to_cents(provider.get("transaction_amount"))
                provider_status = provider["status"]
                if provider_status not in PAYMENT_STATUS_RANK:
                    raise ValueError("Status de pagamento inválido retornado pelo Mercado Pago.")
                provider_currency = provider.get("currency_id")
                currency = (
                    provider_currency
                    if isinstance(provider_currency, str) and len(provider_currency) <= 8
                    else ""
                )
                if currency != "BRL":
                    provider_status = f"currency_mismatch:{provider_status}"
                    current_app.logger.error(
                        "Pagamento Mercado Pago sem moeda BRL confirmada: %s", provider["id"]
                    )
                elif amount != subscription.amount_cents:
                    provider_status = f"amount_mismatch:{provider_status}"
                    current_app.logger.error("Pagamento Mercado Pago não corresponde à assinatura: %s", provider["id"])
                payment = Payment.query.filter_by(provider_id=str(provider["id"])).first()
                if payment:
                    if (
                        payment.subscription_id != subscription.id
                        or payment.restaurant_id != subscription.restaurant_id
                    ):
                        abort(400)
                    if _payment_status_rank(provider_status) >= _payment_status_rank(payment.status):
                        payment.status = provider_status
                        payment.amount_cents = amount
                        payment.currency = currency
                        payment.approved_at = _provider_date(provider.get("date_approved"))
                    else:
                        current_app.logger.info(
                            "Estado antigo de pagamento ignorado: %s", provider["id"]
                        )
                else:
                    payment = Payment(
                        provider_id=str(provider["id"]), restaurant_id=subscription.restaurant_id,
                        subscription_id=subscription.id, amount_cents=amount,
                        currency=currency,
                        status=provider_status,
                        approved_at=_provider_date(provider.get("date_approved")),
                    )
                    db.session.add(payment)
        else:
            current_app.logger.info("Webhook Mercado Pago não aplicável: %s", event_type)
        db.session.add(WebhookEvent(event_key=event_key, event_type=event_type))
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        if WebhookEvent.query.filter_by(event_key=event_key).first():
            return jsonify(received=True, duplicate=True), 200
        current_app.logger.exception("Conflito ao persistir evento do Mercado Pago")
        return jsonify(error="Não foi possível registrar a notificação."), 500
    except OperationalError:
        db.session.rollback()
        if WebhookEvent.query.filter_by(event_key=event_key).first():
            return jsonify(received=True, duplicate=True), 200
        current_app.logger.exception("Conflito concorrente ao persistir evento do Mercado Pago")
        return jsonify(error="Não foi possível registrar a notificação."), 503
    except (requests.RequestException, ValueError, KeyError) as error:
        db.session.rollback()
        current_app.logger.exception("Falha ao processar webhook do Mercado Pago")
        return jsonify(error="Falha ao confirmar a notificação no provedor."), 502
    return jsonify(received=True), 200


def _payment_status_rank(status):
    for prefix in ("currency_mismatch:", "amount_mismatch:"):
        if status.startswith(prefix):
            status = status[len(prefix):]
            break
    return PAYMENT_STATUS_RANK.get(status, -1)


def _provider_date(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


def _amount_to_cents(value):
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or amount < 0:
            raise ValueError("Valor de pagamento inválido.")
        cents = int((amount * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        if cents > 2_147_483_647:
            raise ValueError("Valor de pagamento excede o limite.")
        return cents
    except (InvalidOperation, TypeError) as error:
        raise ValueError("Valor de pagamento inválido.") from error


def _is_mercadopago_url(value):
    if not isinstance(value, str) or len(value) > 1000:
        return False
    parsed = urlparse(value)
    allowed_domains = (
        "mercadopago.com", "mercadopago.com.br", "mercadopago.com.ar",
        "mercadopago.com.mx", "mercadopago.cl", "mercadopago.com.co",
        "mercadopago.com.uy", "mercadopago.com.pe",
    )
    return parsed.scheme == "https" and any(
        parsed.hostname == domain or (parsed.hostname or "").endswith(f".{domain}")
        for domain in allowed_domains
    )
