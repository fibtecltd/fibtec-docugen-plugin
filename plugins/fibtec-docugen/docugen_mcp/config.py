"""docugen_mcp.config -- where the key and the address come from, and nowhere else.

Reasoning:
- **The key comes from one place: the environment variable CLAUDE_PLUGIN_OPTION_API_KEY**, which the
  plugin's manifest fills from a `userConfig` option marked sensitive (`${user_config.api_key}`).
  There is no flag, no file and no tool argument that takes a key, so the model is never asked
  for one and never holds one (docs/fibtec-docugen-plugin-design-spec.md section 4a: a command run
  through Bash does not see a userConfig value, a stdio server in the plugin does).
- The key is never returned, logged or printed. `Settings` hides it from `repr`, and the sentences
  below, which are the only text this module ever produces, are fixed words that name no value.
- The key API's address is a constant (the owner's choice: nothing for a customer to set). It
  ends in `/v1` because the contract's server is `https://api.docugen.fibtec.co.uk/v1` and the
  client appends `/billing`, `/sessions` and the rest to it: without the stage the gateway answers
  every call with its own bare 403. `DOCUGEN_BASE_URL` overrides it for tests; it must be https
  (http only for localhost), with no user name, password, query or fragment, because the key is
  sent to whatever address is here. A value that is not usable is refused, never replaced
  silently, and never echoed.
- A missing key is not a start-up failure: the server starts and lists its tools, and a tool call
  says what to do, so that the model can tell the person instead of the plugin looking broken.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import urlsplit

DEFAULT_BASE_URL = "https://api.docugen.fibtec.co.uk/v1"
KEY_VARIABLE = "CLAUDE_PLUGIN_OPTION_API_KEY"
BASE_URL_VARIABLE = "DOCUGEN_BASE_URL"
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})

PORTAL = "https://docugen.fibtec.co.uk"
CONTACT = "https://fibtec.co.uk/#contact"

MISSING_KEY = (
    "No DocuGen API key is set. Open the DocuGen plugin's settings and enter one (it starts "
    "with dgk_). An organisation owner makes it on the API keys page of the DocuGen portal "
    f"({PORTAL}) with the scope read only, which cannot spend credit or download anything. "
    f"Access to DocuGen is by request during the pilot: {CONTACT}"
)
BAD_KEY = (
    "The DocuGen API key that is set is not a DocuGen key (a DocuGen key starts with dgk_ and "
    "has no spaces). Check it in the DocuGen plugin's settings."
)
BAD_BASE_URL = (
    f"{BASE_URL_VARIABLE} is set to an address this server will not use: it must be an https "
    "address (http only for localhost) with no user name, password, query or fragment. Unset "
    "it to use DocuGen's own address."
)


def clean(value: str | None) -> str | None:
    """`value` stripped, or None when it is empty or an unsubstituted `${user_config...}`
    placeholder, which Claude Code can leave behind for an option that was never set."""
    if value is None:
        return None
    value = value.strip()
    if not value or value.startswith("${"):
        return None
    return value


def key_is_usable(key: str) -> bool:
    return key.startswith("dgk_") and key.isascii() and key.isprintable() and " " not in key


def base_url_is_usable(url: str) -> bool:
    try:
        parts = urlsplit(url)
        _ = parts.port  # raises ValueError for a port that is not a number
    except ValueError:
        return False
    if not parts.hostname or parts.scheme not in ("http", "https"):
        return False
    if parts.username or parts.password or parts.query or parts.fragment:
        return False
    return parts.scheme == "https" or parts.hostname in LOCAL_HOSTS


@dataclass(frozen=True)
class Settings:
    """What the server was started with. `repr` shows no key."""

    api_key: str | None = field(default=None, repr=False)
    base_url: str | None = DEFAULT_BASE_URL

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> Settings:
        env = os.environ if environ is None else environ
        override = clean(env.get(BASE_URL_VARIABLE))
        if override is None:
            base_url: str | None = DEFAULT_BASE_URL
        else:
            base_url = override.rstrip("/") if base_url_is_usable(override) else None
        return cls(api_key=clean(env.get(KEY_VARIABLE)), base_url=base_url)

    def problem(self) -> str | None:
        """The fixed sentence that says what is wrong with the configuration, or None."""
        if self.api_key is None:
            return MISSING_KEY
        if not key_is_usable(self.api_key):
            return BAD_KEY
        if self.base_url is None:
            return BAD_BASE_URL
        return None
