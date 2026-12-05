"""Run Core's per-document IDP task as a standalone Hatchet worker."""

from collections.abc import AsyncGenerator

from repody.extraction import client
from repody.idp_tasks import build_extract_document_tasks
from repody.infra import observability
from repody.infra.queue import hatchet
from repody.settings import get_settings


async def lifespan() -> AsyncGenerator[None]:
    observability.setup()
    try:
        yield
    finally:
        await client.close()


def main() -> None:
    settings = get_settings()
    hatchet_client = hatchet()
    worker = hatchet_client.worker(
        "repody-idp-extraction-worker",
        slots=settings.worker_concurrency,
        labels={"pool": "idp"},
        workflows=list(build_extract_document_tasks(hatchet_client, settings)),
        lifespan=lifespan,
    )
    worker.start()


if __name__ == "__main__":
    main()
