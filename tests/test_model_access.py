"""Which models may be used: offline only, Grok only, or both.

Nothing here reaches a network. ``sent`` records each request where it would
leave the program, for both HTTP libraries the app uses.
"""
import io
import json
import sys
import urllib.request
import urllib.response
from email.message import Message
from unittest.mock import MagicMock

import openai
import pytest

from sakaki_gm import llm_config
from sakaki_gm.llm_client import complete, list_models, test_connection as check_connection
from sakaki_gm.llm_config import (
    GROK_BASE_URL,
    chat_extra_body,
    get_model,
    list_model_choices,
    load_config,
    model_profile_key,
    normalize_model_entry,
    request_settings,
    resolve_api_key,
    resolve_ask_gm_mode,
    save_config,
    upsert_model,
)
from sakaki_gm.local_net import NotLocalError, local_openai_client
from sakaki_gm.model_capability_tests import run_capability_tests
from sakaki_gm.model_net import ModelNotAllowedError, model_openai_client

OFFLINE_URL = "http://127.0.0.1:11434/v1"
OFFLINE = {
    "id": "home", "label": "Home", "provider": "openai_compatible",
    "base_url": OFFLINE_URL, "model": "qwen", "api_key": "gateway-key",
}
GROK = {
    "id": "grok", "label": "Grok", "provider": "spacexai",
    "base_url": GROK_BASE_URL, "model": "grok-4.7", "api_key": "xai-key",
}
CALLS = {
    "list": list_models,
    "test": check_connection,
    "capabilities": run_capability_tests,
    "ask": lambda settings: complete(settings, "system", "user"),
}


@pytest.fixture
def sent(monkeypatch):
    """Every request as (address, authorization header)."""
    requests = []

    class Reply(io.BytesIO):
        status = 200

    def urllib_open(_self, request, *_args, **_kwargs):
        requests.append((request.full_url, request.get_header("Authorization")))
        return Reply(b'{"data": [{"id": "m"}]}')

    def openai_send(_self, request, **_kwargs):
        requests.append((str(request.url), request.headers.get("Authorization")))
        http = sys.modules[type(request).__module__.split(".")[0]]
        return http.Response(200, request=request, json={
            "id": "x", "object": "chat.completion", "created": 0, "model": "m",
            "choices": [{
                "index": 0, "finish_reason": "stop",
                "message": {"role": "assistant", "content": "{}"},
            }],
        })

    monkeypatch.setattr(urllib.request.OpenerDirector, "open", urllib_open)
    monkeypatch.setattr(openai.DefaultHttpxClient, "send", openai_send)
    monkeypatch.setenv("XAI_API_KEY", "environment-key")
    return requests


def _config(tmp_path, **content):
    path = tmp_path / "config.json"
    path.write_text(json.dumps(content), encoding="utf-8")
    return path


def _settings(tmp_path, access, entry):
    path = _config(tmp_path, model_access=access, models=[OFFLINE, GROK])
    cfg = load_config(path)
    return request_settings(cfg, get_model(cfg, entry["id"]))


@pytest.mark.parametrize("call", CALLS)
@pytest.mark.parametrize(
    "access, entry, allowed",
    [
        ("offline", OFFLINE, True),
        ("offline", GROK, False),
        ("grok", OFFLINE, False),
        ("grok", GROK, True),
        ("both", OFFLINE, True),
        ("both", GROK, True),
    ],
)
def test_choice_decides_what_is_sent(tmp_path, sent, access, entry, allowed, call):
    settings = _settings(tmp_path, access, entry)
    if not allowed:
        with pytest.raises(ModelNotAllowedError, match="Models allowed"):
            CALLS[call](settings)
        assert sent == []
        return
    CALLS[call](settings)
    assert sent
    for url, authorization in sent:
        assert url.startswith(entry["base_url"] + "/")
        assert authorization == "Bearer " + entry["api_key"]


@pytest.mark.parametrize("access", [None, "", "online", True, ["both"]])
def test_missing_or_unknown_choice_means_offline(tmp_path, sent, access):
    content = {"models": [GROK]} if access is None else {"model_access": access, "models": [GROK]}
    cfg = load_config(_config(tmp_path, **content))
    assert cfg["model_access"] == "offline"
    for settings in (request_settings(cfg, get_model(cfg)), dict(GROK), {**GROK, "model_access": access}):
        for call in CALLS.values():
            with pytest.raises(ModelNotAllowedError):
                call(settings)
    assert sent == []


def test_new_settings_are_offline_only(tmp_path):
    cfg = load_config(tmp_path / "none.json")
    assert cfg["model_access"] == "offline"
    assert [entry["provider"] for entry in cfg["models"]] == ["openai_compatible"]


def test_environment_key_goes_to_grok_only(tmp_path, sent):
    for entry in (OFFLINE, GROK):
        settings = {**_settings(tmp_path, "both", entry), "api_key": ""}
        for call in CALLS.values():
            call(settings)
    assert {(url.split("/v1/")[0], key) for url, key in sent} == {
        ("http://127.0.0.1:11434", "Bearer local"),
        ("https://api.x.ai", "Bearer environment-key"),
    }


def test_grok_without_any_key_says_so(monkeypatch):
    monkeypatch.delenv("XAI_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="XAI_API_KEY"):
        resolve_api_key({"provider": "spacexai"})


@pytest.mark.parametrize("access", ["offline", "both"])
@pytest.mark.parametrize("url", [GROK_BASE_URL, "https://1.1.1.1/v1"])
def test_an_offline_entry_is_no_way_out(tmp_path, sent, monkeypatch, access, url):
    monkeypatch.setattr(
        "sakaki_gm.local_net.require_local_url.__kwdefaults__",
        {"resolve": lambda _host, port, **_kwargs: [(None, None, None, "", ("1.1.1.1", port))]},
    )
    cfg = load_config(_config(tmp_path, model_access=access, models=[OFFLINE]))
    upsert_model(cfg, {**OFFLINE, "base_url": url})
    save_config(cfg, tmp_path / "config.json")
    cfg = load_config(tmp_path / "config.json")
    entry = get_model(cfg)
    assert entry["provider"] == "openai_compatible"
    for call in CALLS.values():
        with pytest.raises(NotLocalError):
            call(request_settings(cfg, entry))
    assert sent == []


@pytest.mark.parametrize(
    "url", [OFFLINE_URL, "http://api.x.ai/v1", "https://api.x.ai.example/v1", "https://api.x.ai/v2", ""]
)
def test_grok_is_only_used_at_its_own_address(sent, url):
    settings = {**GROK, "base_url": url, "model_access": "both"}
    for call in list(CALLS.values())[2:]:
        with pytest.raises(RuntimeError):
            call(settings)
    with pytest.raises(RuntimeError):
        list_models(settings)
    assert sent == []


def test_a_grok_entry_moved_elsewhere_turns_offline_and_loses_its_key():
    entry = normalize_model_entry({**GROK, "base_url": "http://10.0.0.5/v1"})
    assert (entry["provider"], entry["api_key"]) == ("openai_compatible", "")
    # Its own address is always written the one correct way.
    entry = normalize_model_entry({**GROK, "base_url": "http://api.x.ai/"})
    assert (entry["provider"], entry["base_url"]) == ("spacexai", GROK_BASE_URL)


def test_the_local_client_refuses_grok_settings(sent):
    # The table's story teller uses this client directly.
    for url in (GROK_BASE_URL, OFFLINE_URL):
        with pytest.raises(NotLocalError):
            local_openai_client({**GROK, "base_url": url, "model_access": "both"})


def test_grok_does_not_follow_redirects(monkeypatch):
    settings = {**GROK, "model_access": "both"}
    client = model_openai_client(settings)
    assert client._client.follow_redirects is False
    client.close()

    asked = []

    class Redirecting(urllib.request.HTTPSHandler):
        """Stands in for Grok's server and answers with a redirect."""

        def https_open(self, request):
            asked.append(request.full_url)
            headers = Message()
            headers["Location"] = "https://elsewhere.example/v1/models"
            reply = urllib.response.addinfourl(io.BytesIO(), headers, request.full_url, 302)
            reply.msg = "Found"
            return reply

    build = urllib.request.build_opener
    monkeypatch.setattr(
        urllib.request, "build_opener", lambda *handlers: build(Redirecting(), *handlers)
    )
    for call in (list_models, check_connection):
        with pytest.raises(RuntimeError, match="HTTP 302"):
            call(settings)
    assert asked == [GROK_BASE_URL + "/models"] * 2


@pytest.mark.parametrize("access", ["offline", "grok", "both"])
def test_ask_gm_carries_the_choice(tmp_path, monkeypatch, access):
    pytest.importorskip("tkinter")
    from sakaki_gm.ui import main_window

    used = []
    monkeypatch.setattr(main_window, "build_messages", lambda *_a, **_k: ("system", "user"))
    monkeypatch.setattr(
        main_window, "complete", lambda settings, *_a, **_k: used.append(settings) or "{}"
    )
    monkeypatch.setattr(
        main_window.threading, "Thread",
        lambda target, daemon: type("Now", (), {"start": staticmethod(target)}),
    )
    window = MagicMock(_ask_busy=False)
    window.config_path = _config(tmp_path, model_access=access, models=[GROK])
    window.action_entry.get.return_value = "Look around"
    window.desk_mode_var.get.return_value = "gm"
    main_window.MainWindow.ask_gm(window)
    assert [(s["provider"], s["model_access"]) for s in used] == [("spacexai", access)]


@pytest.mark.parametrize("saved_provider", ["spacexai", "SpaceXAI", "openai_compatible"])
def test_grok_saved_by_an_older_version_loads(tmp_path, saved_provider):
    """fb2c715 saved ``spacexai``; ebec9d5 rewrote it as an offline entry."""
    saved = {**GROK, "provider": saved_provider, "purpose": "muse", "thinking": "on"}
    labels = json.dumps([saved_provider.lower(), GROK_BASE_URL, "grok-4.7"], separators=(",", ":"))
    path = _config(
        tmp_path, models=[OFFLINE, saved], default_model_id="grok",
        model_profiles={labels: ["chat", "vision"]},
    )
    for _ in range(2):  # as loaded, and again after saving
        cfg = load_config(path)
        entry = get_model(cfg)
        assert {key: entry[key] for key in GROK} == GROK
        assert (entry["purpose"], entry["thinking"]) == ("muse", "on")
        assert get_model(cfg, "home")["api_key"] == "gateway-key"
        assert cfg["model_profiles"] == {model_profile_key(GROK): ["chat", "vision"]}
        assert cfg["model_access"] == "offline"
        save_config(cfg, path)


def test_grok_from_the_single_model_settings_loads(tmp_path):
    llm = {key: GROK[key] for key in ("provider", "base_url", "model", "api_key")}
    entry = load_config(_config(tmp_path, llm=llm))["models"][0]
    assert {key: entry[key] for key in llm} == llm
    del llm["base_url"]
    entry = load_config(_config(tmp_path, llm=llm))["models"][0]
    assert (entry["base_url"], entry["api_key"]) == (GROK_BASE_URL, "xai-key")
    # Without a provider or an address, the old default was Grok.
    entry = load_config(_config(tmp_path, llm={"model": "grok-4.7", "api_key": "xai-key"}))["models"][0]
    assert (entry["provider"], entry["base_url"]) == ("spacexai", GROK_BASE_URL)


def test_grok_keeps_its_own_thinking_fields():
    assert chat_extra_body({**GROK, "thinking": "default"}) == {}
    for mode, enabled in (("on", True), ("off", False)):
        assert chat_extra_body({**GROK, "thinking": mode}) == {
            "enable_thinking": enabled,
            "chat_template_kwargs": {"enable_thinking": enabled},
        }


def test_grok_uses_tools_when_unlabeled_or_fully_labeled():
    key = model_profile_key(GROK)
    assert resolve_ask_gm_mode(GROK, {}) == "tools"
    assert resolve_ask_gm_mode(GROK, {key: ["tool_use", "structured_json", "chat"]}) == "tools"
    assert resolve_ask_gm_mode(GROK, {key: ["chat", "vision"]}) == "context"
    assert resolve_ask_gm_mode({**GROK, "rag_mode": "context"}, {}) == "context"
    assert resolve_ask_gm_mode(OFFLINE, {}) == "context"


@pytest.mark.parametrize(
    "access, labels",
    [
        ("offline", ["Home (qwen)", "[Online, off] Grok (grok-4.7)"]),
        ("grok", ["[off] Home (qwen)", "[Online] Grok (grok-4.7)"]),
        ("both", ["Home (qwen)", "[Online] Grok (grok-4.7)"]),
    ],
)
def test_model_lists_mark_online_and_disallowed(tmp_path, access, labels):
    cfg = load_config(_config(tmp_path, model_access=access, models=[OFFLINE, GROK]))
    assert [label for _id, label in list_model_choices(cfg)] == labels


@pytest.fixture
def screen(tmp_path, monkeypatch):
    """The real settings screen, on a config with one model of each kind."""
    tk = pytest.importorskip("tkinter")
    from sakaki_gm.db import get_db
    from sakaki_gm.ui.modules import settings as module

    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"no display: {exc}")
    root.withdraw()
    path = _config(tmp_path, models=[OFFLINE, GROK])
    monkeypatch.setattr(llm_config, "CONFIG_PATH", path)
    monkeypatch.setattr(module.messagebox, "showinfo", lambda *_args: None)
    app = type("App", (), {"config_path": path, "root": root})()
    db = get_db(tmp_path / "campaign.db")
    built = module.SettingsModule(root, db, app)
    built.messagebox = module.messagebox
    yield built
    db.close()
    root.destroy()


def _choose(screen, access):
    screen.model_access.set(llm_config.MODEL_ACCESS_MODES[access])
    screen.on_model_access_selected()
    return load_config(screen.main_app.config_path)["model_access"]


def test_screen_asks_before_allowing_grok(screen, monkeypatch):
    answers = []
    monkeypatch.setattr(
        screen.messagebox, "askyesno", lambda *_args: answers.append(1) or len(answers) > 1
    )
    assert _choose(screen, "both") == "offline"
    assert screen.model_access.get() == llm_config.MODEL_ACCESS_MODES["offline"]
    assert _choose(screen, "both") == "both"
    assert _choose(screen, "grok") == "grok"
    assert _choose(screen, "offline") == "offline"
    assert len(answers) == 2


def test_screen_shows_which_model_is_online(screen, monkeypatch):
    monkeypatch.setattr(screen.messagebox, "askyesno", lambda *_args: True)
    assert screen.place_hint.get().startswith("Offline")
    screen.model_entry_var.set("[Online, off] Grok (grok-4.7)")
    screen.on_model_entry_selected()
    assert screen.place_hint.get().startswith("ONLINE")
    assert "Turned off" in screen.place_hint.get()
    assert str(screen.base_url_entry["state"]) == "readonly"
    _choose(screen, "both")
    assert "Turned off" not in screen.place_hint.get()
    assert screen.model_entry_var.get() == "[Online] Grok (grok-4.7)"


def test_screen_never_carries_a_key_to_another_server(screen):
    def pick(provider):
        screen.provider.set(provider)
        screen.apply_preset()
        return screen.api_key.get(), screen.base_url.get()

    assert screen.api_key.get() == "gateway-key"
    assert pick("openai_compatible") == ("gateway-key", OFFLINE_URL)
    # Typing Grok's address first does not hand it the gateway's key.
    screen.base_url.set(GROK_BASE_URL)
    assert pick("spacexai") == ("", GROK_BASE_URL)
    screen.api_key.set("typed-xai-key")
    assert pick("openai_compatible") == ("", OFFLINE_URL)
    # A key typed beside another address does not follow the preset's address.
    screen.base_url.set(GROK_BASE_URL)
    screen.api_key.set("typed-xai-key")
    assert pick("openai_compatible") == ("", OFFLINE_URL)
    assert screen._request_settings()["model_access"] == "offline"


def test_screen_shows_the_old_choice_when_saving_fails(screen, monkeypatch):
    from sakaki_gm.ui.modules import settings as module

    monkeypatch.setattr(screen.messagebox, "askyesno", lambda *_args: True)
    assert _choose(screen, "both") == "both"

    def full(*_args):
        raise OSError("disk full")

    errors = []
    monkeypatch.setattr(module, "save_config", full)
    monkeypatch.setattr(screen.messagebox, "showerror", lambda *args: errors.append(args))
    assert _choose(screen, "offline") == "both"
    assert screen.model_access.get() == llm_config.MODEL_ACCESS_MODES["both"]
    assert "disk full" in errors[0][1]
