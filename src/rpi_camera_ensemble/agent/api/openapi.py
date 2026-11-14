"""The agent API's OpenAPI schema, as committed in ``openapi.json``.

The snapshot pins the HTTP contract between agent and conductor: a test compares
it with the schema the code generates, so any change to a route, status code or
request/reply model shows up as a diff in review. The package version is left
out, because it changes with every release without changing the contract.

Regenerate after an intended change, from the repository root::

    python -m rpi_camera_ensemble.agent.api.openapi openapi.json
"""

import json
import sys
from pathlib import Path
from typing import Any

from rpi_camera_ensemble.agent.api.factory import create_api


def agent_openapi() -> dict[str, Any]:
    """The agent API schema without the package version."""
    schema = create_api(instance_name="agent").openapi()
    schema["info"].pop("version", None)
    return schema


def dumps(schema: dict[str, Any]) -> str:
    """Stable text form: sorted keys, two-space indent, trailing newline."""
    return json.dumps(schema, indent=2, sort_keys=True) + "\n"


def main(argv: list[str] | None = None) -> None:
    args = sys.argv[1:] if argv is None else argv
    text = dumps(agent_openapi())
    if args:
        Path(args[0]).write_text(text)
    else:
        sys.stdout.write(text)


if __name__ == "__main__":
    main()
