"""LLMClient failure modes, with the provider stubbed."""

from __future__ import annotations

import importlib.util
from types import SimpleNamespace

import pytest

from src.llm import client as client_module
from src.llm import LLMClient, LLMError


@pytest.mark.parametrize(
    "response", ["<html>wrong base url</html>", SimpleNamespace(choices=[SimpleNamespace(message=None)])]
)
def test_malformed_replies_raise_llm_error(response) -> None:
    client = LLMClient("m", "key", "http://localhost")
    client.client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **_: response))
    )
    with pytest.raises(LLMError):
        client.complete("q")


def test_empty_settings_fall_back_to_defaults(monkeypatch) -> None:
    for name in ("LLM_MODEL", "HF_ROUTER_BASE_URL", "HF_ROUTER_MODEL"):
        monkeypatch.setenv(name, "")
    try:
        # A copy: reloading in place would replace LLMError for every other module.
        spec = importlib.util.spec_from_file_location("client_copy", client_module.__file__)
        copy = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(copy)
    finally:
        monkeypatch.undo()
    assert copy.HF_ROUTER_BASE_URL.startswith("https://")
    assert copy.LLM_MODEL and copy.HF_ROUTER_MODEL
