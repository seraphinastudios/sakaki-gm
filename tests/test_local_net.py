import json
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from sakaki_gm.llm_client import complete, list_models, test_connection as check_connection
from sakaki_gm.llm_config import load_config, model_profile_key, resolve_api_key
from sakaki_gm.local_net import NotLocalError, local_openai_client, require_local_url
from sakaki_gm.model_capability_tests import run_capability_tests
from sakaki_gm.net.client import TableClient, TableClientError


def _resolver(*addresses):
    return lambda host, port, **_kwargs: [
        (None, None, None, "", (address, port)) for address in addresses
    ]


@pytest.mark.parametrize(
    "address",
    ["127.0.0.1", "10.0.182.182", "172.16.4.4", "192.168.1.9", "::1", "fd00::5", "::ffff:10.0.0.1"],
)
def test_home_addresses_are_allowed(address):
    url = "http://models.home:11434/v1"
    assert require_local_url(url, resolve=_resolver(address)) == url


@pytest.mark.parametrize(
    "address",
    ["1.1.1.1", "2606:4700::1111", "0.0.0.0", "169.254.169.254", "172.32.0.1", "::ffff:1.1.1.1"],
)
def test_other_addresses_are_refused(address):
    with pytest.raises(NotLocalError):
        require_local_url("https://models.example/v1", resolve=_resolver(address))


def test_one_outside_address_is_enough_to_refuse():
    with pytest.raises(NotLocalError):
        require_local_url("http://mixed/v1", resolve=_resolver("10.0.0.1", "1.1.1.1"))


@pytest.mark.parametrize("url", ["", "ftp://127.0.0.1/", "127.0.0.1:11434", "http://", "http://127.0.0.1:99999999/v1", "http://[::1/v1"])
def test_unusable_urls_are_refused(url):
    with pytest.raises(NotLocalError):
        require_local_url(url)


def test_every_http_path_refuses_an_outside_server(monkeypatch):
    monkeypatch.setattr(
        urllib.request.OpenerDirector,
        "open",
        lambda *_a, **_k: pytest.fail("a request was sent"),
    )
    settings = {"base_url": "https://1.1.1.1/v1", "model": "m", "api_key": "secret"}
    for call in (
        list_models,
        check_connection,
        run_capability_tests,
        lambda chosen: complete(chosen, "system", "user"),
    ):
        with pytest.raises(NotLocalError):
            call(settings)
    with pytest.raises(TableClientError, match="outside this network"):
        TableClient("http://1.1.1.1:8765", secret="secret").health()


@pytest.fixture
def servers():
    """A model server that redirects everything, and the place it points to."""
    seen = {"model": [], "elsewhere": []}

    def handler(name, location=None):
        class Handler(BaseHTTPRequestHandler):
            def _answer(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                seen[name].append(self.path)
                self.send_response(307 if location else 200)
                if location:
                    self.send_header("Location", location + self.path)
                self.send_header("Content-Length", "0")
                self.end_headers()

            do_GET = do_POST = _answer

            def log_message(self, *_args):
                pass

        return Handler

    elsewhere = ThreadingHTTPServer(("127.0.0.1", 0), handler("elsewhere"))
    outside = f"http://127.0.0.1:{elsewhere.server_port}"
    model = ThreadingHTTPServer(("127.0.0.1", 0), handler("model", outside))
    for server in (elsewhere, model):
        threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{model.server_port}/v1", outside, seen
    for server in (elsewhere, model):
        server.shutdown()
        server.server_close()


def test_proxies_and_redirects_are_not_followed(servers, monkeypatch):
    base_url, outside, seen = servers
    for name in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.setenv(name, outside)
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    settings = {"base_url": base_url, "model": "m"}
    with pytest.raises(RuntimeError):
        list_models(settings)
    client = local_openai_client(settings, max_retries=0)
    with pytest.raises(Exception):
        client.chat.completions.create(model="m", messages=[])
    client.close()
    assert seen["model"] == ["/v1/models", "/v1/chat/completions"]
    assert seen["elsewhere"] == []


def test_no_key_is_read_from_the_environment(monkeypatch):
    monkeypatch.setenv("XAI_API_KEY", "cloud-key")
    assert resolve_api_key({"provider": "openai_compatible"}) == "local"


def test_new_and_blank_settings_start_local(tmp_path):
    assert load_config(tmp_path / "none.json")["models"][0]["base_url"].startswith("http://127.0.0.1")
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"models": [{"id": "a", "provider": "openai_compatible", "base_url": "", "api_key": "k"}]}))
    assert load_config(path)["models"][0]["base_url"].startswith("http://127.0.0.1")


def test_saved_cloud_entry_is_kept_but_refused(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"models": [{"id": "a", "provider": "spacexai", "base_url": "https://1.1.1.1/v1", "model": "grok", "api_key": "k"}]}))
    entry = load_config(path)["models"][0]
    assert entry["provider"] == "openai_compatible"
    with pytest.raises(NotLocalError):
        list_models(entry)


def test_unknown_provider_key_without_an_address_is_dropped(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"models": [{"id": "a", "provider": "othercloud", "api_key": "cloud"}]}))
    assert load_config(path)["models"][0]["api_key"] == ""


def test_labels_follow_a_removed_provider(tmp_path):
    def key(provider, model):
        return model_profile_key({"provider": provider, "base_url": "http://10.0.0.5/v1", "model": model})

    path = tmp_path / "config.json"
    path.write_text(json.dumps({"model_profiles": {
        key("openai_compatible", "both"): ["chat"],
        key("spacexai", "both"): ["vision"],
        key("spacexai", "old"): ["tool_use"],
    }}))
    assert load_config(path)["model_profiles"] == {
        key("openai_compatible", "both"): ["chat"],
        key("openai_compatible", "old"): ["tool_use"],
    }
