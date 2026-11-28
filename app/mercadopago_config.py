class MercadoPagoConfigurationError(ValueError):
    pass


_CREDENTIAL_KEYS = {
    "sandbox": (
        "MERCADOPAGO_SANDBOX_ACCESS_TOKEN",
        "MERCADOPAGO_SANDBOX_WEBHOOK_SECRET",
    ),
    "production": (
        "MERCADOPAGO_PRODUCTION_ACCESS_TOKEN",
        "MERCADOPAGO_PRODUCTION_WEBHOOK_SECRET",
    ),
}


def resolve_mercadopago_credentials(config):
    environment = config.get("MERCADOPAGO_ENVIRONMENT")
    if isinstance(environment, str):
        environment = environment.strip().lower()
    if environment not in _CREDENTIAL_KEYS:
        raise MercadoPagoConfigurationError(
            "MERCADOPAGO_ENVIRONMENT deve ser sandbox ou production."
        )

    selected_keys = _CREDENTIAL_KEYS[environment]
    if config.get("MERCADOPAGO_ACCESS_TOKEN") or config.get("MERCADOPAGO_WEBHOOK_SECRET"):
        raise MercadoPagoConfigurationError(
            "Use somente as variáveis de credenciais específicas do ambiente."
        )

    credentials = (config.get(key, "") for key in selected_keys)
    if any(not isinstance(value, str) for value in credentials):
        raise MercadoPagoConfigurationError(
            f"As credenciais selecionadas para {environment} devem ser texto."
        )
    access_token, webhook_secret = (
        config.get(key, "").strip() for key in selected_keys
    )
    if not access_token or not webhook_secret:
        raise MercadoPagoConfigurationError(
            f"Configure {selected_keys[0]} e {selected_keys[1]} para o ambiente {environment}."
        )
    return access_token, webhook_secret
