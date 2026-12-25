"""OpenAI preset, env key fallback, and Ask GM tool-gating tests."""
import json

import pytest

from sakaki_gm.db import get_db
from sakaki_gm.llm_client import complete
from sakaki_gm.llm_config import (
    DEFAULT_CONFIG,
    PRESETS,
    load_config,
    model_profile_key,
    resolve_api_key,
    resolve_ask_gm_mode,
)


def test_presets_keep_spacexai_and_add_openai():
    assert list(PRESETS) == ["spacexai", "openai", "openai_compatible"]
    assert PRESETS["spacexai"] == {
        "base_url": "https://api.x.ai/v1",
        "model": "grok-4.7",
    }
    assert PRESETS["openai"] == {
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-6.2-sol",
    }
    assert PRESETS["openai_compatible"]["base_url"] == "http://127.0.0.1:11434/v1"
    assert DEFAULT_CONFIG["models"][0]["provider"] == "openai_compatible"
    assert DEFAULT_CONFIG["models"][0]["model"] == ""


def test_existing_saved_configs_keep_working(tmp_path):
    config = tmp_path / "config.json"
    config.write_text(
        json.dumps(
            {
                "models": [
                    {
                        "id": "primary",
                        "label": "Default",
                        "provider": "spacexai",
                        "base_url": "https://api.x.ai/v1",
                        "model": "grok-4.7",
                        "api_key": "",
                    },
                    {
                        "id": "local",
                        "label": "Local",
                        "provider": "openai_compatible",
                        "base_url": "http://127.0.0.1:11434/v1",
                        "model": "llama",
                        "api_key": "",
                    },
                ],
                "default_model_id": "primary",
            }
        ),
        encoding="utf-8",
    )
    loaded = load_config(config)
    assert loaded["default_model_id"] == "primary"
    assert loaded["models"][0]["provider"] == "spacexai"
    assert loaded["models"][1]["provider"] == "openai_compatible"
    assert loaded["llm"]["provider"] == "spacexai"

    empty = load_config(tmp_path / "missing.json")
    assert empty["models"][0]["provider"] == "openai_compatible"
    assert empty["models"][0]["base_url"] == PRESETS["openai_compatible"]["base_url"]


def test_openai_blank_key_uses_openai_api_key(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("XAI_API_KEY", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "env-openai-key")
    monkeypatch.setenv("XAI_API_KEY", "env-xai-key")

    assert resolve_api_key({
        "provider": "openai",
        "api_key": "",
    }) == "env-openai-key"
    assert resolve_api_key({
        "provider": "openai",
        "api_key": "typed-openai-key",
    }) == "typed-openai-key"
    assert resolve_api_key({
        "provider": "spacexai",
        "api_key": "",
    }) == "env-xai-key"
    assert resolve_api_key({
        "provider": "openai_compatible",
        "api_key": "",
    }) == "local"


def test_openai_blank_key_does_not_use_xai_or_local(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("XAI_API_KEY", "env-xai-key")
    with pytest.raises(RuntimeError, match="OPENAI_API_KEY"):
        resolve_api_key({"provider": "openai", "api_key": ""})

    monkeypatch.delenv("XAI_API_KEY", raising=False)
    assert resolve_api_key({
        "provider": "openai_compatible",
        "api_key": "",
    }) == "local"


def test_resolve_ask_gm_mode_gates_openai_as_strong():
    official = {
        "provider": "openai",
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-6.2-sol",
        "rag_mode": "tools",
    }
    local = {
        "provider": "openai_compatible",
        "base_url": "http://127.0.0.1:11434/v1",
        "model": "llama-8b",
        "rag_mode": "tools",
    }
    mislabeled_official = {
        "provider": "openai_compatible",
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-6.2-sol",
        "rag_mode": "tools",
    }
    key_official = model_profile_key(official)

    assert resolve_ask_gm_mode(official, {}) == "tools"
    assert resolve_ask_gm_mode(
        official,
        {key_official: ["tool_use", "structured_json", "chat"]},
    ) == "tools"
    assert resolve_ask_gm_mode(
        official,
        {key_official: ["chat", "vision"]},
    ) == "context"
    assert resolve_ask_gm_mode({**official, "rag_mode": "context"}, {}) == "context"

    # Local openai_compatible stays on app-retrieved context until labeled.
    assert resolve_ask_gm_mode(local, {}) == "context"
    # An offline entry at OpenAI's address stays offline; model_net refuses it.
    assert resolve_ask_gm_mode(mislabeled_official, {}) == "context"


def _openai_settings(**overrides):
    settings = {
        "provider": "openai",
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-6.2-sol",
        "api_key": "test",
        "rag_mode": "tools",
        "thinking": "off",
    }
    settings.update(overrides)
    return settings


def _assert_openai_safe_kwargs(kwargs):
    assert "temperature" not in kwargs
    assert "top_p" not in kwargs
    assert kwargs.get("reasoning_effort") != "none"
    reasoning = kwargs.get("reasoning")
    if isinstance(reasoning, dict):
        assert reasoning.get("effort") != "none"
    extra = kwargs.get("extra_body") or {}
    assert extra.get("enable_thinking") is not False
    assert "reasoning_effort" not in extra or extra.get("reasoning_effort") != "none"


def test_openai_no_tool_turn_stays_on_chat_completions():
    calls = []

    class Message:
        content = '{"narration": "The hall is quiet.", "updates": {}}'

    class Choice:
        message = Message()

    class Response:
        choices = [Choice()]

    def create(**kwargs):
        calls.append(kwargs)
        _assert_openai_safe_kwargs(kwargs)
        assert "messages" in kwargs
        assert "tools" not in kwargs
        return Response()

    def respond(**kwargs):
        raise AssertionError("no-tool OpenAI turns should stay on Chat Completions")

    reply = complete(
        _openai_settings(),
        "system",
        "Do not change campaign state.",
        create=create,
        respond=respond,
    )
    assert "hall is quiet" in reply
    assert len(calls) == 1
    assert calls[0]["model"] == "gpt-6.2-sol"


def test_openai_tool_turn_uses_responses_api(tmp_path):
    db_path = tmp_path / "campaign.db"
    db = get_db(db_path)
    db.execute(
        "INSERT INTO notes (title, content) VALUES (?, ?)",
        ("Crown", "The lunar crown is silver."),
    )
    db.commit()
    db.close()
    responses_calls = []

    def create(**kwargs):
        raise AssertionError("OpenAI tool turns must not use Chat Completions")

    def respond(**kwargs):
        responses_calls.append(kwargs)
        _assert_openai_safe_kwargs(kwargs)
        assert kwargs["model"] == "gpt-6.2-sol"
        assert "tools" in kwargs
        assert kwargs["tools"][0]["type"] == "function"
        assert "name" in kwargs["tools"][0]
        assert "function" not in kwargs["tools"][0]
        if len(responses_calls) == 1:
            assert "scratch context_id" in kwargs["instructions"]
            return {
                "id": "resp_1",
                "output": [{
                    "type": "function_call",
                    "call_id": "call_1",
                    "name": "search_documents",
                    "arguments": '{"query":"lunar crown"}',
                }],
            }
        outputs = [
            item for item in kwargs["input"]
            if item.get("type") == "function_call_output"
        ]
        assert outputs
        payload = json.loads(outputs[0]["output"])
        assert payload["documents"][0]["record_id"].startswith("document:")
        assert "silver" in outputs[0]["output"]
        return {
            "output_text": '{"narration":"Silver light.","updates":{}}',
            "output": [],
        }

    reply = complete(
        _openai_settings(),
        "system",
        "Look up the crown. Do not change campaign state.",
        create=create,
        respond=respond,
        tool_db_path=db_path,
        model_profiles={},
    )
    assert "Silver light" in reply
    assert len(responses_calls) == 2
