"""The real IDP worker, with a folder for storage and a model that can be told to fail or stall.

``test_hatchet_embedded`` runs it as its own process, to be able to kill it. Every model request
and every OCR page adds a line to ``calls.log`` in that folder.
"""

import asyncio
import json
import os
import time
from datetime import timedelta
from pathlib import Path
from typing import Any

from PIL import Image

from repody_common.storage import ObjectNotFoundError
from repody_idp import worker
from repody_idp.extraction import client, ocr
from repody_idp.extraction.printed import Line

FOLDER = Path(os.environ.get("IDP_TEST_FOLDER", "."))


class FolderStorage:
    bucket = "audit-documents"

    async def ensure_bucket(self) -> None:
        pass

    async def put_bytes(self, key: str, data: bytes, content_type: str) -> str:
        path = FOLDER / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return self.bucket

    async def get_bytes(
        self,
        key: str,
        *,
        bucket: str | None = None,
        max_bytes: int | None = None,
    ) -> bytes:
        if not (FOLDER / key).exists():
            raise ObjectNotFoundError("Missing object")
        return (FOLDER / key).read_bytes()

    async def delete_older_than(self, prefix: str, age: timedelta) -> int:
        return 0


def _note(line: str) -> int:
    """Write ``line`` down, and how many times it was written before."""
    with (FOLDER / "calls.log").open("a+") as log:
        log.seek(0)
        before = log.read().split("\n").count(line)
        log.write(f"{line}\n")
    return before


async def _chat(request: dict[str, Any]) -> client.Reply:
    """One row a page. When told to, a part of the table fails, stalls or is cut off."""
    wanted = json.loads(request["extra_body"]["chat_template_kwargs"]["template"])
    pages = sum(part["type"] == "image_url" for part in request["messages"][-1]["content"])
    before = _note(f"model {'+'.join(wanted)} {pages}")
    trouble = (FOLDER / "trouble").read_text()
    if "lines" in wanted and before == 0:
        if trouble == "fails" and pages == 1:
            raise TimeoutError("the model did not answer")
        if (trouble == "stalls" and pages == 1) or (trouble == "cut off" and pages == 2):
            await asyncio.sleep(600)
    cut_off = trouble == "cut off" and "lines" in wanted and pages > 2
    data = {"bank": "Atlas", "lines": [{"label": "CB"}] * pages}
    return client.Reply(json.dumps({key: data[key] for key in wanted}), truncated=cut_off)


def _ocr(_image: Image.Image, page: int) -> list[Line]:
    _note(f"ocr {page}")
    time.sleep(0.1)
    return [Line("Atlas CB", page, "ocr")]


if __name__ == "__main__":
    client.chat = _chat
    ocr.read = _ocr
    worker.get_s3_storage = FolderStorage  # type: ignore[assignment]
    worker.main()
