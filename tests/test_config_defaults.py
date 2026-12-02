from pathlib import Path

import pytest

from hp.config import load_config

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_published_config_does_not_connect_outward():
    config = load_config(REPO_ROOT)
    assert config.console.enabled is False
    assert config.console.api_base == ""


def test_enabled_without_api_base_stops(tmp_path: Path):
    (tmp_path / "config.yaml").write_text(
        "console:\n  enabled: true\n  api_base: ''\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="api_base が空"):
        load_config(tmp_path)


def test_local_config_overrides_published_defaults(tmp_path: Path):
    (tmp_path / "config.yaml").write_text(
        "console:\n  enabled: false\n  api_base: ''\n",
        encoding="utf-8",
    )
    (tmp_path / "config.local.yaml").write_text(
        "console:\n  enabled: true\n  api_base: 'https://example.pages.dev'\n",
        encoding="utf-8",
    )
    config = load_config(tmp_path)
    assert config.console.enabled is True
    assert config.console.api_base == "https://example.pages.dev"
