"""Keep model traffic inside the house.

Every request that carries campaign text or an API key goes through this
module. A model server must resolve only to loopback or private addresses, and
environment proxies and redirects are not followed, because either could carry
the request somewhere else.
"""
import ipaddress
import socket
import urllib.request
from urllib.parse import urlsplit


class NotLocalError(RuntimeError):
    """The configured model server is not on this machine or its network."""


# Loopback, the private IPv4 ranges, and IPv6 unique local addresses.
_HOME_NETWORKS = tuple(
    ipaddress.ip_network(network)
    for network in (
        "127.0.0.0/8",
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "::1/128",
        "fc00::/7",
    )
)


def _is_home_address(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%", 1)[0])
    ip = getattr(ip, "ipv4_mapped", None) or ip
    return any(ip.version == net.version and ip in net for net in _HOME_NETWORKS)


def require_local_url(url: str, *, resolve=socket.getaddrinfo) -> str:
    """Return ``url`` unchanged, or raise when any of its addresses is outside.

    The name is resolved again by the HTTP client, so this guards against a
    wrong setting, not against a hostile name server.
    """
    url = str(url or "").strip()
    parts = urlsplit(url)
    host = parts.hostname
    if parts.scheme not in ("http", "https") or not host:
        raise NotLocalError("Set the base URL to a local http:// or https:// address.")
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
        found = {
            info[4][0]
            for info in resolve(host, port, type=socket.SOCK_STREAM)
        }
    except (OSError, UnicodeError, ValueError) as exc:
        raise NotLocalError(f"Could not find the model server {host!r}: {exc}") from exc
    if not found or not all(_is_home_address(address) for address in found):
        raise NotLocalError(
            f"{host} is outside this network. Sakaki GM only sends campaign "
            "text to a model server on this machine or its private network."
        )
    return url


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


def open_local(request, timeout):
    """``urlopen`` for a local server: checked, without proxies or redirects."""
    require_local_url(request.full_url)
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}), _NoRedirect()
    )
    return opener.open(request, timeout=timeout)


def local_openai_client(settings: dict, **options):
    """An OpenAI-style client that can only reach a local server."""
    base_url = require_local_url(settings.get("base_url"))
    from openai import DefaultHttpxClient, OpenAI

    from sakaki_gm.llm_config import resolve_api_key

    return OpenAI(
        api_key=resolve_api_key(settings),
        base_url=base_url,
        http_client=DefaultHttpxClient(trust_env=False, follow_redirects=False),
        **options,
    )
