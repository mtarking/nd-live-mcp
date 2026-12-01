"""Tests for the local `.env` loader used by the MCP server entry point."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from nd.config import load_env_file


def test_env_file_fills_unset_vars_without_overriding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = tmp_path / ".env"
    env.write_text(
        "# comment\n"
        "\n"
        "ND_HOST=https://nd.from-file\n"
        "export ND_USERNAME='admin'\n"
        'ND_PASSWORD="p#ss=word"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("ND_HOST", "https://nd.from-env")
    for name in ("ND_USERNAME", "ND_PASSWORD"):
        # setenv first so monkeypatch restores the original state after the test.
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)

    assert load_env_file(env) is True

    assert os.environ["ND_HOST"] == "https://nd.from-env"
    assert os.environ["ND_USERNAME"] == "admin"
    assert os.environ["ND_PASSWORD"] == "p#ss=word"


def test_missing_env_file_is_a_noop(tmp_path: Path) -> None:
    assert load_env_file(tmp_path / "absent.env") is False
