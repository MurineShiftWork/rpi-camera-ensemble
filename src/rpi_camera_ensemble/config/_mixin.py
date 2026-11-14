from datetime import datetime
from enum import Enum
from pathlib import Path, PurePath
from typing import TYPE_CHECKING, Any, TypeVar, cast
from uuid import UUID

import yaml
from pydantic import BaseModel, ConfigDict

T = TypeVar("T", bound="ConfigMixin")  # TODO: still issues with mypy types


if TYPE_CHECKING:

    class ConfigMixinProtocol:
        """Protocol for type checkers to understand ConfigMixin methods."""

        def to_dict(self) -> dict[str, Any]: ...

        def to_yaml(self, path: Path | str) -> None: ...

        @classmethod
        def from_yaml(cls: type[T], path: Path | str) -> T: ...

        @classmethod
        def create_default_file(
            cls: type[T], path: Path | str, **overrides: Any
        ) -> T: ...


class StrictModel(BaseModel):
    """Base of the input models: config files and API request bodies.

    Unknown keys are an error, so a misspelt field fails validation instead of
    being dropped in favour of its default. Response models stay tolerant
    (pydantic's default) so a client can read replies of a newer agent.

    Error messages leave out the offending input: a config holds the API token,
    and a misspelt ``api_tokn: <token>`` must not print the token in a log or
    traceback. Location and reason still name what to fix.
    """

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class ConfigMixin:
    """YAML serialization helpers for Pydantic config models.

    Mix in alongside ``BaseModel``:

        class MyConfig(ConfigMixin, BaseModel): ...

    Provides ``from_yaml``, ``to_yaml``, ``to_dict``, and ``create_default_file``.
    Path, UUID, datetime, and Enum values are automatically converted to
    JSON-safe types during serialization.
    """

    def to_dict(self) -> dict[str, Any]:
        """
        Convert model to serializable dictionary.
        Handles Path, UUID, datetime, Enum types.
        """
        # Cast self to BaseModel for type checking
        if not isinstance(self, BaseModel):
            raise TypeError("ConfigMixin must be used with BaseModel")

        data = cast("BaseModel", self).model_dump(mode="json")
        return ConfigMixin._serialize_types(data)

    @staticmethod
    def _serialize_types(obj: Any) -> Any:
        """Recursively convert types to serializable formats."""
        if isinstance(obj, dict):
            return {k: ConfigMixin._serialize_types(v) for k, v in obj.items()}
        elif isinstance(obj, list | tuple):
            return [ConfigMixin._serialize_types(item) for item in obj]
        elif isinstance(obj, PurePath | UUID):
            return str(obj)
        elif isinstance(obj, datetime):
            return obj.isoformat()
        elif isinstance(obj, Enum):
            return obj.value
        else:
            return obj

    def to_yaml(self, path: Path | str) -> None:
        """Save model to YAML file."""
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)

        with path.open("w") as f:
            yaml.dump(
                self.to_dict(),
                f,
                default_flow_style=False,
                sort_keys=False,
                allow_unicode=True,
            )

    @classmethod
    def _from_yaml_string(cls: type[T], yaml_string: str) -> T:
        """Load and validate model from YAML string."""
        if not issubclass(cls, BaseModel):
            raise TypeError("ConfigMixin must be used with BaseModel")

        data = yaml.safe_load(yaml_string)
        return cast("type[BaseModel]", cls).model_validate(data)  # type: ignore[return-value]

    @classmethod
    def from_yaml(cls: type[T], path: Path | str) -> T:
        """Load and validate model from YAML file."""
        with Path(path).open("r") as f:
            return cls._from_yaml_string(yaml_string=f.read())

    @classmethod
    def create_default_file(cls: type[T], path: Path | str, **overrides: Any) -> T:
        """
        Create default config instance and save to file.

        Args:
            path: File path to save config
            **overrides: Override default field values

        Returns:
            Created config instance
        """
        instance = cls(**overrides)
        instance.to_yaml(path)
        return instance
