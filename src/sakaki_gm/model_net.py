"""Choose the connection for a model: the local network, Grok or OpenAI.

Offline models always go through local_net. Only a Grok or OpenAI entry may
leave the network, only to that service's fixed address, and only when the
owner's choice in Settings (``model_access``) allows that service. Settings
without that choice count as offline only. Everything is checked before a key
is read or anything is sent.
"""
import urllib.request

from sakaki_gm.llm_config import (
    MODEL_ACCESS_MODES,
    OnlineService,
    model_allowed,
    normalize_model_access,
    online_service,
    resolve_api_key,
)
from sakaki_gm.local_net import NoRedirect, local_openai_client, open_local


class ModelNotAllowedError(RuntimeError):
    """The owner's choice in Settings does not permit this model."""


def _checked_service(settings: dict) -> OnlineService | None:
    """The online service to connect to, or None for the local network.

    Raises when this model may not be used.
    """
    service = online_service(settings)
    access = normalize_model_access(settings.get("model_access"))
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
    if service is None:
        return local_openai_client(settings, **options)
    from openai import DefaultHttpxClient, OpenAI

    return OpenAI(
        api_key=resolve_api_key(settings),
        base_url=service.base_url,
        http_client=DefaultHttpxClient(follow_redirects=False),
        **options,
    )
