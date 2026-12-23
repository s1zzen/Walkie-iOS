#!/usr/bin/env bash
# Pydantic-схемы из openapi.yml. Файл generated.py руками не правится – перегенерировать после правок контракта.
set -euo pipefail
cd "$(dirname "$0")/.."
out=src/walkie_api/schemas/generated.py
uv run datamodel-codegen --input openapi.yml --input-file-type openapi --output "$out" \
  --output-model-type pydantic_v2.BaseModel --strict-types str int float bool \
  --use-standard-collections --use-union-operator --target-python-version 3.11 \
  --field-constraints --use-annotated --use-double-quotes --disable-timestamp \
  --capitalise-enum-members --use-schema-description --formatters ruff-format 2>/dev/null
# Свободный payload событий: JsonValue вместо Any.
sed -i.bak -e 's/dict\[str, Any\]/dict[str, JsonValue]/' -e 's/^from typing import Annotated, Any, Literal$/from typing import Annotated, Literal/' \
  -e 's/^    AwareDatetime,$/    AwareDatetime,\n    JsonValue,/' "$out"
rm -f "$out.bak"
