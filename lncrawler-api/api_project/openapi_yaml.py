"""YAML rendering of the committed ``openapi.yaml``.

The options and representers are those of drf-spectacular's
``OpenApiYamlRenderer``, which rendered the committed file until the last
DRF route moved to Ninja. Copied here so the file stays byte-identical
without the package. The one representer left out is drf-spectacular's
``ErrorDetail`` (a DRF type): no generated schema contains one, and keeping
it would keep ``rest_framework`` imported by the schema build.
"""

from collections import OrderedDict
from datetime import time, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

import yaml
from django.utils.safestring import SafeString
from yaml import CSafeDumper as _DumperBase


# libyaml is required (the import above fails without it): the pure-Python
# dumper folds long lines with emoji differently, so the bytes would differ.
class _OpenApiDumper(_DumperBase):
    def ignore_aliases(self, data: object) -> bool:
        # No YAML anchors or aliases: the output stays plain and portable.
        return True


def _multiline_str(dumper: Any, data: str) -> Any:
    # Multi-line strings become literal blocks; everything else keeps the
    # default scalar style.
    scalar = dumper.represent_str(data)
    scalar.style = "|" if "\n" in data else None
    return scalar


def _decimal(dumper: Any, data: Decimal) -> Any:
    # Fractionless decimals are integers, without a "!! float" tag.
    value = f"{data:f}"
    if "." in value:
        return dumper.represent_scalar("tag:yaml.org,2002:float", value)
    return dumper.represent_scalar("tag:yaml.org,2002:int", value)


def _timedelta(dumper: Any, data: timedelta) -> Any:
    return dumper.represent_str(str(data.total_seconds()))


def _time(dumper: Any, data: time) -> Any:
    return dumper.represent_str(data.isoformat())


def _uuid(dumper: Any, data: UUID) -> Any:
    return dumper.represent_str(str(data))


def _safe_string(dumper: Any, data: SafeString) -> Any:
    # SafeString(str) is not stripped by str(); round-trip it through bytes.
    return dumper.represent_str(data.encode().decode())


def _ordered_dict(dumper: Any, data: OrderedDict[Any, Any]) -> Any:
    return dumper.represent_dict(dict(data))


_OpenApiDumper.add_representer(str, _multiline_str)
_OpenApiDumper.add_representer(Decimal, _decimal)
_OpenApiDumper.add_representer(timedelta, _timedelta)
_OpenApiDumper.add_representer(time, _time)
_OpenApiDumper.add_representer(UUID, _uuid)
_OpenApiDumper.add_representer(SafeString, _safe_string)
_OpenApiDumper.add_representer(OrderedDict, _ordered_dict)


def dump_openapi(document: dict[str, Any]) -> bytes:
    """Render an OpenAPI document as the committed YAML bytes (UTF-8)."""
    text: str = yaml.dump(
        document,
        default_flow_style=False,
        sort_keys=False,
        allow_unicode=True,
        Dumper=_OpenApiDumper,
    )
    return text.encode("utf-8")
