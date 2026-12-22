"""Option loading."""

import json

import pytest

from media_fetcher.config import ConfigError, load


def write(tmp_path, **options):
    path = tmp_path / "options.json"
    path.write_text(json.dumps(options))
    return path


def test_defaults_without_a_token(tmp_path):
    cfg = load(write(tmp_path))
    assert (cfg.max_jobs, cfg.keep_minutes, cfg.allow_any_site, cfg.log_level) == (
        2,
        60,
        False,
        "INFO",
    )
    assert cfg.max_size_mb == 2000
    assert cfg.token == "" and cfg.trust_home_assistant is True
    assert load(write(tmp_path, token="  ")).token == ""


def test_a_set_token_is_kept(tmp_path):
    cfg = load(
        write(
            tmp_path,
            token=" my-token ",
            max_jobs=4,
            keep_minutes=5,
            allow_any_site=True,
            log_level="debug",
        )
    )
    assert cfg.token == "my-token"
    assert (cfg.max_jobs, cfg.keep_minutes, cfg.allow_any_site, cfg.log_level) == (
        4,
        5,
        True,
        "DEBUG",
    )


def test_home_assistant_can_lose_its_trust(tmp_path):
    assert load(write(tmp_path, trust_home_assistant=False)).trust_home_assistant is False
    assert load(write(tmp_path, trust_home_assistant=True)).trust_home_assistant is True


@pytest.mark.parametrize(
    "bad",
    [
        {"max_jobs": 0},
        {"max_jobs": "2"},
        {"max_jobs": True},
        {"keep_minutes": 0},
        {"keep_minutes": 100000},
        {"log_level": "loud"},
        {"max_size_mb": 0},
        {"max_size_mb": 100001},
    ],
)
def test_invalid_values_are_named(tmp_path, bad):
    with pytest.raises(ConfigError, match=next(iter(bad))):
        load(write(tmp_path, **bad))


def test_unreadable_options(tmp_path):
    with pytest.raises(ConfigError, match="not readable"):
        load(tmp_path / "missing.json")
    (tmp_path / "list.json").write_text("[]")
    with pytest.raises(ConfigError, match="no options"):
        load(tmp_path / "list.json")


def test_the_config_defaults_match_the_code(tmp_path):
    from pathlib import Path

    import yaml

    config = yaml.safe_load(
        (Path(__file__).resolve().parents[1] / "media_fetcher/config.yaml").read_text()
    )
    cfg = load(write(tmp_path, **config["options"]))
    assert cfg == load(write(tmp_path))
    assert (
        set(config["options"])
        == set(config["schema"])
        == {
            "token",
            "trust_home_assistant",
            "max_jobs",
            "keep_minutes",
            "max_size_mb",
            "allow_any_site",
            "log_level",
        }
    )
