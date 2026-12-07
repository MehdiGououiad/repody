"""Export ``repody-core``'s OpenAPI 3.1 schema and rule catalog for TypeScript generation."""

import json
from pathlib import Path

from repody_core.main import create_app
from repody_rules.catalog import catalog

API_DIR = Path(__file__).resolve().parents[3] / "lib" / "api"


def main() -> None:
    API_DIR.mkdir(parents=True, exist_ok=True)
    (API_DIR / "core-openapi.json").write_text(
        json.dumps(create_app().openapi(), indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    (API_DIR / "catalog.json").write_text(
        json.dumps(catalog().model_dump(by_alias=True), indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )


if __name__ == "__main__":
    main()
