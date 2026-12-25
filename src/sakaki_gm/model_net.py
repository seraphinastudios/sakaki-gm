"""Choose the connection for a model: the local network, Grok or OpenAI.

Offline models always go through local_net. Only a Grok or OpenAI entry may
leave the network, only to that service's fixed address, and only when the
owner's choice in Settings (``model_access``) allows that service. Settings
without that choice count as offline only. Everything is checked before a key
is read or anything is sent. Settings that name their ``config_path`` are
checked against the choice saved there now, and a client checks it again before
each request, so a choice taken back also stops a turn that has begun.
"""
import urllib.request

from sakaki_gm.llm_config import (
    MODEL_ACCESS_MODES,
    OnlineService,
    load_config,
    model_allowed,
    normalize_model_access,
    official_openai_endpoint,
    online_service,
    resolve_api_key,
)
from sakaki_gm.local_net import (
    NoRedirect,
    local_openai_client,
    open_local,
    openai_client,
)


class ModelNotAllowedError(RuntimeError):
    """The owner's choice in Settings does not permit this model."""


def _checked_service(settings: dict) -> OnlineService | None:
    """The online service to connect to, or None for the local network.

    Raises when this model may not be used.
    """
    service = online_service(settings)
    path = settings.get("config_path")
    saved = load_config(path) if path else settings
    access = normalize_model_access(saved.get("model_access"))
    # A file that cannot be read says "offline", which may be more than was allowed.
    before = normalize_model_access(settings.get("model_access", access))
    if model_allowed(settings, access) and not model_allowed(settings, before):
        access = before
    if not model_allowed(settings, access):
        kind = f"{service.name}, which is online" if service else "an offline model"
        raise ModelNotAllowedError(
            f"This model is {kind}, but Settings allows: "
            f"{MODEL_ACCESS_MODES[access]}. Choose another model, or change "
            "“Models allowed” in Settings."
        )
    address = str(settings.get("base_url") or "").strip().rstrip("/")
    if service and address != service.base_url:
        raise ModelNotAllowedError(
            f"{service.name} is only used at {service.base_url}."
        )
    return service


def _open_online(request, timeout):
    # urllib would repeat the key to wherever a redirect points.
    return urllib.request.build_opener(NoRedirect()).open(request, timeout=timeout)


def model_opener(settings: dict):
    """The ``urlopen`` to use for this model's server."""
    return _open_online if _checked_service(settings) else open_local


def model_openai_client(settings: dict, **options):
    """An OpenAI-style client for this model, local or online."""
    service = _checked_service(settings)
    options["before_request"] = lambda: _checked_service(settings)
    if service is None:
        return local_openai_client(settings, **options)
    return openai_client(
        resolve_api_key(settings),
        service.base_url,
        trust_env=True,
        organization=official_openai_endpoint(settings),
        **options,
    )
