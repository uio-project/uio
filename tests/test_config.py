"""Tests for uio.config — load_config defaults and [attribution] block."""

from __future__ import annotations

import pytest

from uio.config import load_config


def test_load_config_default_attribution_enabled(tmp_path):
    """load_config() returns attribution.enabled = True when no uio.toml exists."""
    cfg = load_config(path=str(tmp_path / "nonexistent.toml"))
    assert cfg["attribution"]["enabled"] is True


def test_load_config_attribution_disabled_via_toml(tmp_path):
    """[attribution] enabled = false in uio.toml is respected."""
    toml_file = tmp_path / "uio.toml"
    toml_file.write_bytes(b"[attribution]\nenabled = false\n")
    cfg = load_config(path=str(toml_file))
    assert cfg["attribution"]["enabled"] is False


def test_load_config_attribution_enabled_explicit_true(tmp_path):
    """[attribution] enabled = true is preserved when explicitly set."""
    toml_file = tmp_path / "uio.toml"
    toml_file.write_bytes(b"[attribution]\nenabled = true\n")
    cfg = load_config(path=str(toml_file))
    assert cfg["attribution"]["enabled"] is True


def test_load_config_attribution_absent_defaults_to_true(tmp_path):
    """When [attribution] is absent from uio.toml the default (True) is used."""
    toml_file = tmp_path / "uio.toml"
    toml_file.write_bytes(b"[runtime]\ntimeout = 60\n")
    cfg = load_config(path=str(toml_file))
    assert cfg["attribution"]["enabled"] is True


def test_load_config_attribution_key_present_in_result(tmp_path):
    """The 'attribution' key is always present in the returned dict."""
    cfg = load_config(path=str(tmp_path / "nonexistent.toml"))
    assert "attribution" in cfg


def test_load_config_attribution_enabled_string_false_is_coerced(tmp_path):
    """A string 'false' value for attribution.enabled is coerced to bool False.

    TOML enforces native bool types, so this scenario arises when the value is
    set programmatically (e.g. via environment variable or a non-TOML code path)
    rather than from a real TOML file.  The coercion is tested here via the
    public _coerce_attribution helper used internally by load_config().
    """
    from uio.config import _coerce_attribution

    assert _coerce_attribution({"enabled": "false"})["enabled"] is False
    assert _coerce_attribution({"enabled": "False"})["enabled"] is False
    assert _coerce_attribution({"enabled": "0"})["enabled"] is False
    assert _coerce_attribution({"enabled": "no"})["enabled"] is False
    assert _coerce_attribution({"enabled": ""})["enabled"] is False


def test_load_config_attribution_enabled_string_true_is_coerced(tmp_path):
    """A non-empty non-falsy string value for attribution.enabled is coerced to bool True."""
    from uio.config import _coerce_attribution

    assert _coerce_attribution({"enabled": "true"})["enabled"] is True
    assert _coerce_attribution({"enabled": "True"})["enabled"] is True
    assert _coerce_attribution({"enabled": "1"})["enabled"] is True
    assert _coerce_attribution({"enabled": "yes"})["enabled"] is True


def test_resolve_provider_order(monkeypatch):
    """--provider wins over LLM_PROVIDER, which wins over default_provider."""
    from uio.config import resolve_provider

    cfg = {"runtime": {"default_provider": "gemini"}}
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    assert resolve_provider(None, cfg) == "gemini"
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    assert resolve_provider(None, cfg) == "openai"
    assert resolve_provider("ollama", cfg) == "ollama"


def test_resolve_provider_none_when_unset(monkeypatch):
    """With no flag, no LLM_PROVIDER and no default_provider, the chain auto-routes."""
    from uio.config import resolve_provider

    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    assert resolve_provider(None, {"runtime": {"default_provider": None}}) is None


def test_resolve_timeout_order(tmp_path):
    """--timeout wins over the definition's timeout:, which wins over uio.toml."""
    from uio.config import resolve_timeout

    cfg = {"runtime": {"timeout": 300}}
    defn = tmp_path / "a.agent.md"
    defn.write_text("---\nname: a\ndescription: d\ntimeout: 600\n---\nBody.")
    assert resolve_timeout(None, str(defn), cfg) == 600
    assert resolve_timeout(30, str(defn), cfg) == 30

    defn.write_text("---\nname: a\ndescription: d\n---\nBody.")
    assert resolve_timeout(None, str(defn), cfg) == 300


def test_resolve_timeout_invalid_or_missing_falls_back_to_config(tmp_path):
    """An invalid timeout: or a missing definition falls back to uio.toml."""
    from uio.config import resolve_timeout

    cfg = {"runtime": {"timeout": 300}}
    defn = tmp_path / "a.agent.md"
    defn.write_text("---\nname: a\ndescription: d\ntimeout: 0\n---\nBody.")
    assert resolve_timeout(None, str(defn), cfg) == 300
    assert resolve_timeout(None, str(tmp_path / "missing.agent.md"), cfg) == 300


# ── the commands use the two orders ────────────────────────────────────────────


@pytest.mark.parametrize(
    ("args", "env", "given"),
    [
        ([], {}, {"provider": "gemini", "timeout": 7}),
        ([], {"LLM_PROVIDER": "ollama"}, {"provider": "ollama", "timeout": 7}),
        (
            ["--provider", "openai", "--timeout", "3"],
            {"LLM_PROVIDER": "ollama"},
            {"provider": "openai", "timeout": 3},
        ),
    ],
)
def test_agent_run_hands_the_resolved_provider_and_timeout_to_the_run(
    tmp_path, monkeypatch, args, env, given
):
    """The two functions are tested above. This is the wiring: what `agent run` passes on."""
    from unittest.mock import patch

    from click.testing import CliRunner

    from uio.cli.main import main

    (tmp_path / ".uio" / "agents").mkdir(parents=True)
    (tmp_path / "uio.toml").write_text('[runtime]\ndefault_provider = "gemini"\ntimeout = 111\n')
    (tmp_path / ".uio" / "agents" / "t.agent.md").write_text(
        "---\nname: t\ndescription: d\ntimeout: 7\n---\nSay hi and stop.\n"
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    seen = {}

    def fake_run(*_args, **kwargs):
        seen.update(provider=kwargs.get("provider"), timeout=kwargs.get("timeout"))
        return "ok"

    with patch("uio.cli.agent.run_agent", side_effect=fake_run):
        result = CliRunner().invoke(main, ["agent", "run", "t", *args])
    assert result.exit_code == 0, result.output
    assert seen == given
