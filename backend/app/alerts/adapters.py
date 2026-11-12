"""AI evaluator adapter resolution without selecting or buying a provider.

TG4 defines the injection point and validates environment configuration.  The
repository intentionally ships no default paid-cloud implementation; an
approved provider can register a factory later without changing policy/outbox
code.  Resolution failures are data, not worker-fatal exceptions.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass

from app.alerts.decision import DecisionAdapter
from app.core.config import Settings


AdapterFactory = Callable[..., DecisionAdapter]


def _deepseek_adapter_factory(*, api_key, model, base_url):
    from app.alerts.deepseek_adapter import DeepSeekDecisionAdapter

    return DeepSeekDecisionAdapter(api_key=api_key, model=model, base_url=base_url)


# Explicitly registered providers. Nothing is called unless settings enable AI,
# name the provider/model and supply a key.
DEFAULT_FACTORIES: Mapping[str, AdapterFactory] = {"deepseek": _deepseek_adapter_factory}


@dataclass(frozen=True)
class AdapterResolution:
    adapter: DecisionAdapter | None
    status: str
    provider: str | None
    model: str | None


def resolve_ai_adapter(
    settings: Settings,
    *,
    factories: Mapping[str, AdapterFactory] | None = None,
) -> AdapterResolution:
    """Resolve an explicitly configured adapter while keeping secrets opaque."""
    enabled = settings.ai_evaluation_enabled or settings.ai_enabled
    provider = str(settings.ai_provider or "").strip().lower() or None
    model = str(settings.ai_model or "").strip() or None
    if not enabled:
        return AdapterResolution(None, "ai_disabled", provider, model)
    if provider is None:
        return AdapterResolution(None, "ai_provider_not_configured", None, model)
    if model is None:
        return AdapterResolution(None, "ai_model_not_configured", provider, None)
    if settings.ai_api_key is None or not settings.ai_api_key.get_secret_value().strip():
        return AdapterResolution(None, "ai_api_key_not_configured", provider, model)
    factory = {**DEFAULT_FACTORIES, **(factories or {})}.get(provider)
    if factory is None:
        return AdapterResolution(None, "ai_provider_adapter_not_installed", provider, model)
    try:
        adapter = factory(
            api_key=settings.ai_api_key,
            model=model,
            base_url=settings.ai_base_url,
        )
    except Exception:
        return AdapterResolution(None, "ai_provider_adapter_initialization_failed", provider, model)
    return AdapterResolution(adapter, "ready", provider, model)
