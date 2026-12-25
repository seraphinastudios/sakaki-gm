"""Which models may be used: offline ones, Grok, OpenAI, or several of them.

Nothing here reaches a network. ``sent`` records each request where it would
leave the program, for both HTTP libraries the app uses.
"""
import io
import json
import sys
import urllib.request
import urllib.response
from base64 import b64encode
from email.message import Message
from pathlib import Path
from unittest.mock import MagicMock

import openai
import pytest

from sakaki_gm import llm_config
from sakaki_gm.db import get_db
from sakaki_gm.llm_client import (
    _openai_respond, complete, list_models, test_connection as check_connection,
)
from sakaki_gm.llm_config import (
    GROK_BASE_URL,
    MODEL_ACCESS_MODES,
    OPENAI_BASE_URL,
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
from sakaki_gm.referee import consult_main

OFFLINE_URL = "http://127.0.0.1:11434/v1"
OFFLINE = {
    "id": "home", "label": "Home", "provider": "openai_compatible",
    "base_url": OFFLINE_URL, "model": "qwen", "api_key": "gateway-key",
}
GROK = {
    "id": "grok", "label": "Grok", "provider": "spacexai",
    "base_url": GROK_BASE_URL, "model": "grok-4.7", "api_key": "xai-key",
}
OPENAI = {
    "id": "openai", "label": "OpenAI", "provider": "openai",
    "base_url": OPENAI_BASE_URL, "model": "gpt-6.2-sol", "api_key": "openai-key",
}
ENTRIES = [OFFLINE, GROK, OPENAI]
ALLOWED = {
    "offline": ["home"],
    "grok": ["grok"],
    "both": ["home", "grok"],
    "openai": ["openai"],
    "offline_openai": ["home", "openai"],
    "all": ["home", "grok", "openai"],
}
EVERY_CHOICE = [
    pytest.param(access, entry, entry["id"] in ids, id=f"{access}-{entry['id']}")
    for access, ids in ALLOWED.items()
    for entry in ENTRIES
]
CALLS = {
    "list": list_models,
    "test": check_connection,
    "capabilities": run_capability_tests,
    "ask": lambda settings: complete(settings, "system", "user"),
}


@pytest.fixture
def sent(monkeypatch):
    """Every request as (address, authorization header), and the chat bodies.

    ``answer`` may be set to a function that returns (status, JSON) for a chat
    request, or None for the usual answer.
    """

    class Requests(list):
        answer = None

    requests = Requests()
    requests.bodies = []
    requests.headers = []
    http = sys.modules[openai.DefaultHttpxClient.__mro__[1].__module__.split(".")[0]]

    class Reply(io.BytesIO):
        status = 200

    def urllib_open(_self, request, *_args, **_kwargs):
        requests.append((request.full_url, request.get_header("Authorization")))
        return Reply(b'{"data": [{"id": "m"}]}')

    def openai_send(_self, request):
        requests.append((str(request.url), request.headers.get("Authorization")))
        requests.bodies.append(json.loads(request.content))
        requests.headers.append({name.lower(): value for name, value in request.headers.items()})
        special = requests.answer() if requests.answer else None
        if special:
            return http.Response(special[0], request=request, json=special[1])
        if request.url.path.endswith("/responses"):
            return http.Response(200, request=request, json={
                "id": "x", "object": "response", "created_at": 0, "model": "m",
                "output": [{
                    "id": "y", "type": "message", "role": "assistant",
                    "status": "completed",
                    "content": [{"type": "output_text", "text": "{}", "annotations": []}],
                }],
            })
        return http.Response(200, request=request, json={
            "id": "x", "object": "chat.completion", "created": 0, "model": "m",
            "choices": [{
                "index": 0, "finish_reason": "stop",
                "message": {"role": "assistant", "content": "{}"},
            }],
        })

    monkeypatch.setattr(urllib.request.OpenerDirector, "open", urllib_open)
    monkeypatch.setattr(http.HTTPTransport, "handle_request", openai_send)
    monkeypatch.setenv("XAI_API_KEY", "environment-key")
    monkeypatch.setenv("OPENAI_API_KEY", "openai-environment-key")
    return requests


def _config(tmp_path, **content):
    path = tmp_path / "config.json"
    path.write_text(json.dumps(content), encoding="utf-8")
    return path


def _settings(tmp_path, access, entry):
    path = _config(tmp_path, model_access=access, models=ENTRIES)
    cfg = load_config(path)
    return request_settings(cfg, get_model(cfg, entry["id"]), path)


@pytest.mark.parametrize("call", CALLS)
@pytest.mark.parametrize("access, entry, allowed", EVERY_CHOICE)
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


def test_every_choice_is_covered():
    assert list(ALLOWED) == list(MODEL_ACCESS_MODES)


@pytest.mark.parametrize("access, entry, allowed", EVERY_CHOICE)
def test_the_choice_holds_for_turns_with_tools(tmp_path, sent, access, entry, allowed):
    """OpenAI's Responses API has a client of its own; the others keep Chat Completions."""
    path = tmp_path / "campaign.db"
    get_db(path).close()
    settings = {**_settings(tmp_path, access, entry), "thinking": "off"}

    def ask():
        return complete(settings, "system", "PLAYER ACTION\nLook", tool_db_path=path, model_profiles={})

    if not allowed:
        for call in (ask, lambda: _openai_respond(settings)):
            with pytest.raises(ModelNotAllowedError):
                call()
        assert sent == []
        return
    assert ask() == "{}"
    route = "/responses" if entry is OPENAI else "/chat/completions"
    assert sent == [(entry["base_url"] + route, "Bearer " + entry["api_key"])]


def _take_back(tmp_path, entry):
    """Save a choice that no longer allows ``entry``."""
    path = tmp_path / "config.json"
    cfg = load_config(path)
    cfg["model_access"] = "grok" if entry is OFFLINE else "offline"
    save_config(cfg, path)


def _lookup_call(entry):
    """A model's answer that asks for a lookup."""
    name, arguments = "search_documents", '{"query": "crown"}'
    if entry is OPENAI:
        return {
            "id": "x", "object": "response", "created_at": 0, "model": "m",
            "output": [
                {"id": "r", "type": "reasoning", "summary": [], "encrypted_content": "sealed"},
                {"id": "f", "type": "function_call", "call_id": "c", "name": name,
                 "arguments": arguments, "status": "completed"},
            ],
        }
    return {
        "id": "x", "object": "chat.completion", "created": 0, "model": "m",
        "choices": [{"index": 0, "finish_reason": "tool_calls", "message": {
            "role": "assistant", "content": None,
            "tool_calls": [{"id": "c", "type": "function",
                            "function": {"name": name, "arguments": arguments}}],
        }}],
    }


@pytest.mark.parametrize("taken_back", [False, True])
@pytest.mark.parametrize("entry", ENTRIES, ids=lambda entry: entry["id"])
def test_a_choice_taken_back_stops_between_lookups(tmp_path, sent, entry, taken_back):
    path = tmp_path / "campaign.db"
    db = get_db(path)
    db.execute("INSERT INTO notes (title, content) VALUES ('Crown', 'The crown is cursed.')")
    db.commit()
    db.close()
    settings = _settings(tmp_path, "all", entry)

    def answer():
        if len(sent) > 1:
            return None
        if taken_back:
            _take_back(tmp_path, entry)
        return 200, _lookup_call(entry)

    sent.answer = answer

    def ask():
        return complete(
            settings, "system", "PLAYER ACTION\nLook", tool_db_path=path,
            model_profiles={model_profile_key(entry): ["tool_use", "structured_json"]},
        )

    if not taken_back:
        assert ask() == "{}"
        assert len(sent) == 2 and "cursed" in json.dumps(sent.bodies[1])
        return
    with pytest.raises(ModelNotAllowedError):
        ask()
    assert len(sent) == 1 and "cursed" not in json.dumps(sent.bodies)


@pytest.mark.parametrize("status", [400, 500])
@pytest.mark.parametrize("entry", ENTRIES, ids=lambda entry: entry["id"])
def test_a_choice_taken_back_stops_every_second_attempt(tmp_path, sent, entry, status):
    """400 is asked again without JSON mode, 500 by the openai library itself."""
    settings = _settings(tmp_path, "all", entry)

    def answer():
        _take_back(tmp_path, entry)
        return status, {"error": {"message": "no"}}

    sent.answer = answer
    with pytest.raises(ModelNotAllowedError):
        complete(settings, "system", "user")
    assert len(sent) == 1


def test_a_choice_taken_back_stops_the_capability_tests(tmp_path, sent):
    settings = _settings(tmp_path, "all", OPENAI)
    sent.answer = lambda: _take_back(tmp_path, OPENAI)
    with pytest.raises(ModelNotAllowedError):
        run_capability_tests(settings)
    assert len(sent) == 1


def test_openai_is_asked_to_store_nothing(tmp_path, sent):
    path = tmp_path / "campaign.db"
    get_db(path).close()
    settings = _settings(tmp_path, "all", OPENAI)
    sent.answer = lambda: (200, _lookup_call(OPENAI)) if len(sent) == 1 else None
    complete(settings, "system", "PLAYER ACTION\nLook", tool_db_path=path, model_profiles={})
    first, second = sent.bodies
    for body in (first, second):
        assert body["store"] is False
        assert body["include"] == ["reasoning.encrypted_content"]
    # The reasoning goes back as it came, without empty fields added.
    assert second["input"][1:3] == _lookup_call(OPENAI)["output"]
    complete(settings, "system", "user")
    assert sent.bodies[-1]["store"] is False
    # Other servers may refuse a field they do not know.
    for entry in (OFFLINE, GROK):
        complete(_settings(tmp_path, "all", entry), "system", "user")
        assert "store" not in sent.bodies[-1]


def test_an_openai_model_that_does_not_reason_still_answers(tmp_path, sent):
    path = tmp_path / "campaign.db"
    get_db(path).close()
    settings = _settings(tmp_path, "all", OPENAI)
    refusal = {"error": {"message": "Encrypted content is not supported with this model."}}
    sent.answer = lambda: (
        (400, refusal) if "include" in sent.bodies[-1]
        else (200, _lookup_call(OPENAI)) if len(sent) == 2 else None)
    complete(settings, "system", "PLAYER ACTION\nLook", tool_db_path=path, model_profiles={})
    assert ["include" in body for body in sent.bodies] == [True, False, False]
    assert all(body["store"] is False for body in sent.bodies)
    # Any other refusal is shown, not tried again.
    sent.bodies.clear()
    sent.answer = lambda: (400, {"error": {"message": "no such model"}})
    with pytest.raises(openai.BadRequestError):
        complete(settings, "system", "PLAYER ACTION\nLook", tool_db_path=path, model_profiles={})
    assert len(sent.bodies) == 1


@pytest.mark.parametrize("content", [None, "{broken", "[]"])
def test_an_unreadable_choice_allows_nothing_new(tmp_path, sent, content):
    settings = _settings(tmp_path, "openai", OFFLINE)
    path = Path(settings["config_path"])
    path.unlink() if content is None else path.write_text(content, encoding="utf-8")
    for call in CALLS.values():
        with pytest.raises(ModelNotAllowedError):
            call(settings)
    assert sent == []


def test_a_local_address_with_a_password_uses_it(tmp_path, sent):
    address = OFFLINE["base_url"].replace("//", "//me:p%40ss@")
    complete({**_settings(tmp_path, "offline", OFFLINE), "base_url": address}, "system", "user")
    assert sent.headers[-1]["authorization"] == "Basic " + b64encode(b"me:p@ss").decode()


def test_capability_tests_fit_each_service(tmp_path, sent):
    for entry in ENTRIES:
        run_capability_tests(_settings(tmp_path, "all", entry))
        limits = {"temperature", "max_tokens"} & set(sent.bodies[-1])
        assert limits == (set() if entry is OPENAI else {"temperature", "max_tokens"})


def test_the_librarys_environment_headers_stay_out(tmp_path, sent, monkeypatch):
    monkeypatch.setenv("OPENAI_ORG_ID", "org-id")
    monkeypatch.setenv("OPENAI_PROJECT_ID", "project-id")
    monkeypatch.setenv("OPENAI_ADMIN_KEY", "admin-key")
    monkeypatch.setenv(
        "OPENAI_CUSTOM_HEADERS",
        "Authorization: Bearer gateway-secret\nX-Gateway: gateway-secret\n"
        "Host: elsewhere.example\nUser-Agent: gateway-secret\nOpenAI-Project: gateway-secret\n"
        "X-Stainless-Gateway: gateway-secret\nX-Stainless-Raw-Response: gateway-secret",
    )
    path = tmp_path / "campaign.db"
    get_db(path).close()
    account = {"openai-organization": "org-id", "openai-project": "project-id"}
    for entry in ENTRIES:
        settings = _settings(tmp_path, "all", entry)
        complete(settings, "system", "user")
        complete(settings, "system", "PLAYER ACTION\nLook", tool_db_path=path, model_profiles={})
        if entry is OFFLINE:
            # As the web table uses it, with a changed copy of the client.
            local_openai_client(settings).with_options(max_retries=0).chat.completions.create(
                model="m", messages=[]
            )
        for headers in sent.headers:
            assert "secret" not in str(headers) and "admin" not in str(headers)
            assert headers["authorization"] == "Bearer " + entry["api_key"]
            assert headers["host"] == entry["base_url"].split("/")[2]
            assert {k: v for k, v in headers.items() if k.startswith("openai-")} == (
                account if entry is OPENAI else {}
            )
        sent.headers.clear()


@pytest.mark.parametrize("access, entry, allowed", EVERY_CHOICE)
def test_the_choice_holds_for_the_consult_command(
    tmp_path, sent, monkeypatch, capsys, access, entry, allowed
):
    monkeypatch.setattr(llm_config, "CONFIG_PATH", _config(
        tmp_path, model_access=access, default_model_id=entry["id"],
        models=[{**one, "thinking": "off"} for one in ENTRIES],
    ))
    code = consult_main(["--campaign", str(tmp_path / "campaign.db"), "--action", "I look around."])
    out, err = capsys.readouterr()
    if not allowed:
        assert (code, out, sent) == (1, "", [])
        assert "Models allowed" in err and entry["api_key"] not in err
        return
    assert code == 0 and json.loads(out)["possible"] is True
    assert sent == [(entry["base_url"] + "/chat/completions", "Bearer " + entry["api_key"])]
    fields = {"reasoning_effort", "enable_thinking", "chat_template_kwargs"} & set(sent.bodies[0])
    assert fields == {
        "home": {"reasoning_effort"},
        "grok": {"enable_thinking", "chat_template_kwargs"},
        "openai": set(),
    }[entry["id"]]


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


def test_environment_keys_go_to_their_own_service_only(tmp_path, sent):
    for entry in ENTRIES:
        settings = {**_settings(tmp_path, "all", entry), "api_key": ""}
        for call in CALLS.values():
            call(settings)
    assert {(url.split("/v1/")[0], key) for url, key in sent} == {
        ("http://127.0.0.1:11434", "Bearer local"),
        ("https://api.x.ai", "Bearer environment-key"),
        ("https://api.openai.com", "Bearer openai-environment-key"),
    }


def test_grok_without_any_key_says_so(monkeypatch):
    monkeypatch.delenv("XAI_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="XAI_API_KEY"):
        resolve_api_key({"provider": "spacexai"})


@pytest.mark.parametrize("access", ["offline", "both", "all"])
@pytest.mark.parametrize("url", [GROK_BASE_URL, OPENAI_BASE_URL, "https://1.1.1.1/v1"])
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


@pytest.mark.parametrize(
    "url",
    [OFFLINE_URL, GROK_BASE_URL, "http://api.openai.com/v1", "https://api.openai.com.example/v1", ""],
)
def test_openai_is_only_used_at_its_own_address(sent, url):
    settings = {**OPENAI, "base_url": url, "model_access": "all"}
    for call in (list_models, _openai_respond, model_openai_client):
        with pytest.raises(RuntimeError):
            call(settings)
    assert sent == []


def test_an_openai_entry_moved_elsewhere_turns_offline_and_loses_its_key():
    for url in ("http://10.0.0.5/v1", GROK_BASE_URL):
        for before_choice in (False, True):
            entry = normalize_model_entry({**OPENAI, "base_url": url}, before_choice=before_choice)
            assert (entry["provider"], entry["api_key"]) == ("openai_compatible", "")
    entry = normalize_model_entry({**OPENAI, "base_url": ""})
    assert (entry["provider"], entry["base_url"]) == ("openai", OPENAI_BASE_URL)


@pytest.mark.parametrize("saved_provider", ["openai", "openai_compatible"])
def test_openai_saved_before_the_choice_loads_but_stays_off(tmp_path, saved_provider):
    path = _config(tmp_path, models=[{**OPENAI, "provider": saved_provider}])
    for _ in range(2):  # as loaded, and again after saving
        cfg = load_config(path)
        assert {key: get_model(cfg)[key] for key in OPENAI} == OPENAI
        assert cfg["model_access"] == "offline"
        save_config(cfg, path)


def test_a_grok_entry_moved_elsewhere_turns_offline_and_loses_its_key():
    entry = normalize_model_entry({**GROK, "base_url": "http://10.0.0.5/v1"})
    assert (entry["provider"], entry["api_key"]) == ("openai_compatible", "")
    # Its own address is always written the one correct way.
    entry = normalize_model_entry({**GROK, "base_url": "http://api.x.ai/"})
    assert (entry["provider"], entry["base_url"]) == ("spacexai", GROK_BASE_URL)


@pytest.mark.parametrize("entry", [GROK, OPENAI])
def test_the_local_client_refuses_online_settings(sent, entry):
    # The table's story teller uses this client directly.
    for url in (entry["base_url"], OFFLINE_URL):
        with pytest.raises(NotLocalError):
            local_openai_client({**entry, "base_url": url, "model_access": "all"})


@pytest.mark.parametrize("entry", [GROK, OPENAI])
def test_online_services_do_not_follow_redirects(monkeypatch, entry):
    settings = {**entry, "model_access": "all"}
    client = model_openai_client(settings)
    assert client._client.follow_redirects is False
    client.close()

    asked = []

    class Redirecting(urllib.request.HTTPSHandler):
        """Stands in for the service's server and answers with a redirect."""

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
    assert asked == [entry["base_url"] + "/models"] * 2


@pytest.fixture
def desk(tmp_path, monkeypatch):
    """The desk's Ask GM and consult code on a real campaign, without a window."""
    pytest.importorskip("tkinter")
    from sakaki_gm.ui import main_window

    class Finished(main_window.threading.Thread):
        def start(self):
            super().start()
            self.join()

    monkeypatch.setattr(main_window.threading, "Thread", Finished)
    window = MagicMock(_ask_busy=False, _pending_consult=None)
    window.db_path = tmp_path / "campaign.db"
    window.db = get_db(window.db_path)
    window._desk_seat.return_value = None
    window.action_entry.get.return_value = "Look around"
    window.desk_mode_var.get.return_value = "gm"
    window.root.after.side_effect = lambda _delay, call: call()
    for name in ("ask_gm", "_ask_tell_story", "consult_referee_desk"):
        method = getattr(main_window.MainWindow, name)
        setattr(window, name, method.__get__(window))
    yield window
    window.db.close()


def _failure(window):
    return [type(call.args[0]) for call in window._ask_failed.call_args_list]


@pytest.mark.parametrize("access, entry, allowed", EVERY_CHOICE)
def test_the_choice_holds_at_the_desk(tmp_path, sent, desk, access, entry, allowed):
    desk.config_path = _config(
        tmp_path, model_access=access, models=ENTRIES, default_model_id=entry["id"]
    )
    for ask, finished in (
        (desk.ask_gm, desk._ask_check_finished),
        (lambda: desk._ask_tell_story(None), desk._ask_finished),
        (desk.consult_referee_desk, desk._consult_finished),
    ):
        ask()
        assert finished.called is allowed
    assert _failure(desk) == ([] if allowed else [ModelNotAllowedError] * 3)
    assert len(sent) == (3 if allowed else 0)
    for url, authorization in sent:
        assert url.startswith(entry["base_url"] + "/")
        assert authorization == "Bearer " + entry["api_key"]


def test_the_story_obeys_a_choice_changed_after_the_check(tmp_path, sent, desk):
    desk.config_path = _config(tmp_path, model_access="all", models=[OPENAI])
    desk.ask_gm()
    assert len(sent) == 1
    cfg = load_config(desk.config_path)
    cfg["model_access"] = "grok"
    save_config(cfg, desk.config_path)
    desk._ask_tell_story(None)
    assert len(sent) == 1
    assert _failure(desk) == [ModelNotAllowedError]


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
        ("offline_openai", ["Home (qwen)", "[Online, off] Grok (grok-4.7)"]),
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
    path = _config(tmp_path, models=ENTRIES)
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


def test_screen_names_the_service_that_was_off(screen, monkeypatch):
    asked = []
    monkeypatch.setattr(
        screen.messagebox, "askyesno", lambda *args: asked.append(args) or True
    )
    _choose(screen, "both")
    assert asked[0][0] == "Allow Grok" and "OpenAI" not in asked[0][1]
    # Grok was allowed before, so only OpenAI is asked about.
    assert _choose(screen, "all") == "all"
    assert asked[1][0] == "Allow OpenAI" and "xAI" not in asked[1][1]
    assert OPENAI_BASE_URL in asked[1][1]
    _choose(screen, "openai")
    _choose(screen, "offline")
    assert len(asked) == 2
    _choose(screen, "all")
    assert asked[2][0] == "Allow Grok and OpenAI"


def test_screen_does_not_turn_grok_into_openai_unasked(screen, monkeypatch):
    monkeypatch.setattr(screen.messagebox, "askyesno", lambda *_args: True)
    _choose(screen, "grok")
    monkeypatch.setattr(screen.messagebox, "askyesno", lambda *_args: False)
    for access in ("openai", "offline_openai", "all"):
        assert _choose(screen, access) == "grok"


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


@pytest.mark.parametrize("field, other", [("model", "llama3.1:8b"), ("base_url", "http://10.0.0.5/v1")])
def test_screen_labels_do_not_follow_a_typed_name(screen, field, other):
    key = model_profile_key(OFFLINE)
    for name in ("tool_use", "structured_json"):
        screen.model_capabilities[name].set(True)
    screen.save_llm()
    getattr(screen, field).set(other)
    # Save is pressed while the field still has the focus.
    screen.save_llm()
    profiles = load_config(screen.main_app.config_path)["model_profiles"]
    assert profiles[key] == ["tool_use", "structured_json"]
    assert profiles[model_profile_key({**OFFLINE, field: other})] == []
    getattr(screen, field).set(OFFLINE[field])
    assert screen.model_capabilities["tool_use"].get() is True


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
    assert pick("openai") == ("", OPENAI_BASE_URL)
    assert "OPENAI_API_KEY" in screen.key_hint.get()
    assert screen.place_hint.get().startswith("ONLINE: runs at OpenAI")
    screen.api_key.set("typed-openai-key")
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
