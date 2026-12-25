from sakaki_gm.llm_client import selected_campaign_tools
from sakaki_gm.llm_config import (
    AI_TOOL_NAMES,
    ai_assist_mode,
    effective_ai_assist_mode,
    enabled_ai_tools,
    load_config,
    model_profile_key,
    normalize_ai_assist_mode,
    normalize_enabled_ai_tools,
    purpose_forces_muse,
    resolve_ask_gm_mode,
    save_config,
)
from sakaki_gm.rag_tools import CAMPAIGN_TOOLS


def test_ai_assist_mode_defaults_and_normalizes(tmp_path):
    config = tmp_path / "config.json"
    loaded = load_config(config)
    assert ai_assist_mode(loaded) == "manager"
    assert normalize_ai_assist_mode("MUSE") == "muse"
    assert normalize_ai_assist_mode("nope") == "manager"
    loaded["ui"]["ai_assist_mode"] = "muse"
    save_config(loaded, config)
    assert ai_assist_mode(load_config(config)) == "muse"


def test_enabled_ai_tools_defaults_and_filters():
    assert normalize_enabled_ai_tools(None) == list(AI_TOOL_NAMES)
    assert normalize_enabled_ai_tools(["search_documents", "nope", "search_documents"]) == [
        "search_documents"
    ]
    settings = {"enabled_ai_tools": ["inspect_location", "search_objects"]}
    assert enabled_ai_tools(settings) == ["inspect_location", "search_objects"]
    selected = selected_campaign_tools(settings)
    names = [tool["function"]["name"] for tool in selected]
    assert names == ["search_objects", "inspect_location"]
    assert len(CAMPAIGN_TOOLS) == len(AI_TOOL_NAMES)


def test_muse_and_empty_tools_force_context_mode():
    strong = {
        "provider": "openai_compatible",
        "base_url": "http://127.0.0.1:11434/v1",
        "model": "qwen3:14b",
        "rag_mode": "tools",
        "enabled_ai_tools": list(AI_TOOL_NAMES),
    }
    labels = {model_profile_key(strong): ["tool_use", "structured_json"]}
    assert resolve_ask_gm_mode(strong, labels, assist_mode="muse") == "context"
    assert (
        resolve_ask_gm_mode(
            {**strong, "enabled_ai_tools": []}, labels, assist_mode="manager"
        )
        == "context"
    )
    assert resolve_ask_gm_mode(strong, labels, assist_mode="manager") == "tools"


def test_model_purpose_muse_overrides_desk_manager(tmp_path):
    config = tmp_path / "config.json"
    cfg = load_config(config)
    cfg["ui"]["ai_assist_mode"] = "manager"
    save_config(cfg, config)
    loaded = load_config(config)
    assert ai_assist_mode(loaded) == "manager"
    assert purpose_forces_muse("Muse")
    assert purpose_forces_muse("narration-only")
    assert not purpose_forces_muse("manager")
    assert (
        effective_ai_assist_mode(loaded, model_entry={"purpose": "muse"})
        == "muse"
    )
    assert (
        effective_ai_assist_mode(loaded, model_entry={"purpose": ""})
        == "manager"
    )
