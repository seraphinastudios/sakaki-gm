"""Keep offline-model and table traffic inside the house.

Every request to an offline model server or a campaign table goes through this
module. The online services, Grok and OpenAI, are handled in model_net.py.
The server must resolve only to loopback or private addresses, and
environment proxies and redirects are not followed, because either could carry
the request somewhere else.
"""
import ipaddress
import os
import socket
import urllib.request
from base64 import b64encode
from urllib.parse import unquote, urlsplit


class NotLocalError(RuntimeError):
    """The configured server is not on this machine or its network."""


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
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError as exc:
        raise NotLocalError(f"The server address is not valid: {exc}") from exc
    if parts.scheme not in ("http", "https") or not host:
        raise NotLocalError("Set a local http:// or https:// server address.")
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
        found = {
            info[4][0]
            for info in resolve(host, port, type=socket.SOCK_STREAM)
        }
    except (OSError, UnicodeError, ValueError) as exc:
        raise NotLocalError(f"Could not find the server {host!r}: {exc}") from exc
    outside = sorted(address for address in found if not _is_home_address(address))
    if outside or not found:
        raise NotLocalError(
            f"{host} is outside this network ({', '.join(outside) or 'no address'}). "
            "Sakaki GM only uses servers on this machine or its private network."
        )
    return url


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


def open_local(request, timeout):
    """``urlopen`` for a local server: checked, without proxies or redirects."""
    require_local_url(request.full_url)
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}), NoRedirect()
    )
    return opener.open(request, timeout=timeout)


def openai_client(
    api_key, base_url, *, trust_env, organization=False, before_request=None,
    on_request=None, **options
):
    """An OpenAI-style client that sends only the headers chosen here.

    The openai library adds headers of its own from the environment:
    OPENAI_CUSTOM_HEADERS, which can even replace the key, OPENAI_ORG_ID and
    OPENAI_PROJECT_ID. They go to whatever server the client uses, so each
    request's headers are written anew, and the last two are sent only with
    ``organization``. ``before_request`` runs before every request, also before
    the library's own retries, and may raise to stop it. ``on_request`` gets every
    HTTP request with those headers, and may add to them.
    """
    from openai import DefaultHttpxClient, OpenAI

    class Client(OpenAI):
        def _prepare_options(self, options):
            if before_request is not None:
                before_request()
            return super()._prepare_options(options)

    authorization = f"Bearer {api_key}"
    address = urlsplit(str(base_url))
    if address.username or address.password:  # http://name:password@server
        name, password = unquote(address.username or ""), unquote(address.password or "")
        authorization = "Basic " + b64encode(f"{name}:{password}".encode()).decode()

    def write_headers(request):
        # The library reads this note of its own when the answer comes.
        raw = request.headers.get("X-Stainless-Raw-Response")
        headers = {
            **({"X-Stainless-Raw-Response": raw} if raw in ("true", "stream", "raw") else {}),
            "Host": request.url.netloc.decode("ascii"),
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Content-Length": str(len(request.read())),
            "User-Agent": "sakaki-gm",
            "Authorization": authorization,
        }
        if organization:
            for name, variable in (
                ("OpenAI-Organization", "OPENAI_ORG_ID"),
                ("OpenAI-Project", "OPENAI_PROJECT_ID"),
            ):
                if os.environ.get(variable):
                    headers[name] = os.environ[variable]
        request.headers.clear()
        request.headers.update(headers)

    return Client(
        api_key=api_key,
        base_url=base_url,
        http_client=DefaultHttpxClient(
            trust_env=trust_env,
            follow_redirects=False,
            event_hooks={"request": [write_headers, *([on_request] if on_request else [])]},
        ),
        **options,
    )


def local_openai_client(settings: dict, **options):
    """An OpenAI-style client that can only reach a local server."""
    from sakaki_gm.llm_config import online_service, resolve_api_key

    service = online_service(settings)
    if service:
        # Its key must not reach a local server, whatever the address says.
        raise NotLocalError(
            f"{service.name} is online. Choose an offline model here."
        )
    base_url = require_local_url(settings.get("base_url"))
    return openai_client(
        resolve_api_key(settings), base_url, trust_env=False, **options
    )
