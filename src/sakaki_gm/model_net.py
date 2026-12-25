"""Choose the connection for a model: the local network, or Grok.

Offline models always go through local_net. Only a Grok entry may leave the
network, only to Grok's fixed address, and only when the owner's choice in
Settings (``model_access``) allows it. Settings without that choice count as
offline only. Everything is checked before a key is read or anything is sent.
"""
import urllib.request

from sakaki_gm.llm_config import (
    GROK_BASE_URL,
    MODEL_ACCESS_MODES,
    is_online_model,
    model_allowed,
    normalize_model_access,
    resolve_api_key,
)
from sakaki_gm.local_net import NoRedirect, local_openai_client, open_local


class ModelNotAllowedError(RuntimeError):
    """The owner's choice in Settings does not permit this model."""


def _goes_online(settings: dict) -> bool:
    """Whether to connect to Grok; raise when this model may not be used."""
    online = is_online_model(settings)
    access = normalize_model_access(settings.get("model_access"))
    if not model_allowed(settings, access):
        kind = "Grok, which is online" if online else "an offline model"
        raise ModelNotAllowedError(
            f"This model is {kind}, but Settings allows: "
            f"{MODEL_ACCESS_MODES[access]}. Choose another model, or change "
            "“Models allowed” in Settings."
        )
    if online and str(settings.get("base_url") or "").strip().rstrip("/") != GROK_BASE_URL:
        raise ModelNotAllowedError(f"Grok is only used at {GROK_BASE_URL}.")
    return online


def _open_grok(request, timeout):
    # urllib would repeat the key to wherever a redirect points.
    return urllib.request.build_opener(NoRedirect()).open(request, timeout=timeout)


def model_opener(settings: dict):
    """The ``urlopen`` to use for this model's server."""
    return _open_grok if _goes_online(settings) else open_local


def model_openai_client(settings: dict, **options):
    """An OpenAI-style client for this model, local or Grok."""
    if not _goes_online(settings):
        return local_openai_client(settings, **options)
    from openai import DefaultHttpxClient, OpenAI

    return OpenAI(
        api_key=resolve_api_key(settings),
        base_url=GROK_BASE_URL,
        http_client=DefaultHttpxClient(follow_redirects=False),
        **options,
    )
