"""The model server (vLLM on Modal, or a local llama-server), through the official openai SDK.

It takes at most AUDIT_INFERENCE_CONCURRENCY requests from one process at a time (its parallel
slots), so documents and pages can be sent concurrently without queueing on it.
"""

import contextlib
from collections.abc import Awaitable, Callable

import openai
from repody_idp.extraction.client import (
    Reply as Reply,
)
from repody_idp.extraction.client import (
    _client as _client,
)
from repody_idp.extraction.client import (
    _slots as _slots,
)
from repody_idp.extraction.client import (
    chat as chat,
)
from repody_idp.extraction.client import (
    close as close,
)

from repody.settings import get_settings

# A model server that is up answers its model list in well under this; one that scales to zero
# (Modal) holds the request while its container starts.
WAKE_PROBE_SECONDS = 2.0


async def wake(on_asleep: Callable[[], Awaitable[None]]) -> bool:
    """Wait until the NuExtract server is up, calling ``on_asleep`` first if it is starting
    (it scales to zero after idle time); True when it was asleep. Errors are left to the
    extraction requests, which report them on the document."""
    client = _client()
    try:
        await client.with_options(timeout=WAKE_PROBE_SECONDS, max_retries=0).models.list()
        return False
    except openai.APITimeoutError:
        pass
    except openai.APIError:
        return False
    await on_asleep()
    with contextlib.suppress(openai.APIError):
        await client.with_options(max_retries=0).models.list()  # the inference timeout
    return True


async def model_available() -> bool | None:
    """Whether the NuExtract server answers and serves the configured model; None when it is not
    asked (AUDIT_INFERENCE_PROBE=false, an endpoint that scales to zero)."""
    settings = get_settings()
    if not settings.inference_probe:
        return None
    try:
        models = await _client().with_options(timeout=5, max_retries=0).models.list()
    except openai.APIError:  # connection, timeout and HTTP errors
        return False
    return any(model.id == settings.inference_model for model in models.data)
