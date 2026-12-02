"""Export ``repody-core``'s OpenAPI 3.1 schema for TypeScript client generation."""

import json
from pathlib import Path

from repody_core.main import create_app

API_DIR = Path(__file__).resolve().parents[3] / "lib" / "api"


def main() -> None:
    API_DIR.mkdir(parents=True, exist_ok=True)
    path = API_DIR / "core-openapi.json"
    path.write_text(
        json.dumps(create_app().openapi(), indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )


if __name__ == "__main__":
    main()
