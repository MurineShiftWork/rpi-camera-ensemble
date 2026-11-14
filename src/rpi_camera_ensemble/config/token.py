"""Where the agent API token comes from, on the agent and on the conductor.

One shared secret per ensemble: the agent requires it as a bearer token on every
command and on its logs and config; the conductor sends it on every request. Both
take it from their config (agent YAML ``api_token``, ensemble YAML ``api_token``)
or, if that is unset, from the ``RCE_API_TOKEN`` environment variable, so it can
live in a machine-local file instead of a shared config repository.
"""

import os

from pydantic import SecretStr

API_TOKEN_ENV = "RCE_API_TOKEN"


def resolve_api_token(configured: SecretStr | str | None) -> str | None:
    """The configured token, else ``$RCE_API_TOKEN``; None if neither is set."""
    if isinstance(configured, SecretStr):
        configured = configured.get_secret_value()
    value = configured or os.environ.get(API_TOKEN_ENV, "")
    return value.strip() or None
