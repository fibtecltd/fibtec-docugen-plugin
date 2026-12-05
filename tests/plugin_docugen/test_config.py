"""Where the key and the address come from: the environment, and the rules for each."""

from __future__ import annotations

import pytest

from docugen_mcp.config import (
    BAD_BASE_URL,
    BAD_KEY,
    DEFAULT_BASE_URL,
    MISSING_KEY,
    Settings,
    base_url_is_usable,
    clean,
    key_is_usable,
)


@pytest.mark.parametrize("value", [None, "", "   ", "\n", "${user_config.api_key}", "${x"])
def test_an_empty_or_unsubstituted_value_counts_as_not_set(value):
    assert clean(value) is None
    assert Settings.from_env({"CLAUDE_PLUGIN_OPTION_API_KEY": value or ""}).problem() == MISSING_KEY


def test_a_value_is_trimmed():
    assert clean("  dgk_abc \n") == "dgk_abc"


@pytest.mark.parametrize(
    ("key", "usable"),
    [
        ("dgk_abcd_efgh", True),
        ("pyvar_abcdefgh", False),
        ("sk-ant-xxxxxxxx", False),
        ("dgk_has space", False),
        ("dgk_new\nline", False),
        ("dgk_nön-ascii", False),
        ("", False),
    ],
)
def test_only_a_docugen_key_shape_is_used(key, usable):
    assert key_is_usable(key) is usable


@pytest.mark.parametrize(
    ("url", "usable"),
    [
        ("https://api.docugen.fibtec.co.uk/v1", True),
        ("https://example.com", True),
        ("http://127.0.0.1:8080/v1", True),
        ("http://localhost:9/v1", True),
        ("http://[::1]:9/v1", True),
        ("http://example.com/v1", False),  # plain http away from this machine
        ("http://127.0.0.1.example.com/v1", False),
        ("https://u:p@example.com/v1", False),
        ("https://u@example.com/v1", False),
        ("https://example.com/v1?a=b", False),
        ("https://example.com/v1#frag", False),
        ("https://example.com:notaport/v1", False),
        ("ftp://example.com", False),
        ("file:///etc/passwd", False),
        ("https://", False),
        ("not a url", False),
        ("", False),
    ],
)
def test_the_address_the_key_goes_to_is_https_or_this_machine(url, usable):
    assert base_url_is_usable(url) is usable


def test_the_default_address_is_the_key_apis_own_with_its_stage():
    settings = Settings.from_env({"CLAUDE_PLUGIN_OPTION_API_KEY": "dgk_a_b"})

    assert settings.base_url == DEFAULT_BASE_URL == "https://api.docugen.fibtec.co.uk/v1"
    assert settings.problem() is None


def test_an_override_replaces_the_default_and_loses_a_trailing_slash():
    settings = Settings.from_env(
        {"CLAUDE_PLUGIN_OPTION_API_KEY": "dgk_a_b", "DOCUGEN_BASE_URL": "http://127.0.0.1:8080/v1/"}
    )

    assert settings.base_url == "http://127.0.0.1:8080/v1"


def test_an_override_that_is_not_usable_is_refused_and_never_replaced_by_the_default():
    settings = Settings.from_env(
        {"CLAUDE_PLUGIN_OPTION_API_KEY": "dgk_a_b", "DOCUGEN_BASE_URL": "http://example.com/v1"}
    )

    assert settings.base_url is None
    assert settings.problem() == BAD_BASE_URL


def test_an_empty_override_or_a_placeholder_is_the_default():
    for value in ("", "  ", "${user_config.base_url}"):
        env = {"CLAUDE_PLUGIN_OPTION_API_KEY": "dgk_a_b", "DOCUGEN_BASE_URL": value}
        assert Settings.from_env(env).base_url == DEFAULT_BASE_URL


def test_the_problems_come_in_a_fixed_order_and_name_no_value():
    secret = "dgk_" + "q" * 30
    assert Settings.from_env({}).problem() == MISSING_KEY
    assert Settings.from_env({"CLAUDE_PLUGIN_OPTION_API_KEY": "nope"}).problem() == BAD_KEY
    both = Settings.from_env({"CLAUDE_PLUGIN_OPTION_API_KEY": secret, "DOCUGEN_BASE_URL": "http://x.com"})
    assert both.problem() == BAD_BASE_URL
    for sentence in (MISSING_KEY, BAD_KEY, BAD_BASE_URL):
        assert secret not in sentence


def test_settings_never_show_the_key_in_a_repr():
    secret = "dgk_" + "q" * 30

    assert secret not in repr(Settings.from_env({"CLAUDE_PLUGIN_OPTION_API_KEY": secret}))
    assert secret not in str(Settings.from_env({"CLAUDE_PLUGIN_OPTION_API_KEY": secret}))
