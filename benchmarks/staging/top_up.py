# ruff: noqa: T201 - a script: it reports on stdout
"""Give the test accounts enough credits for a test run on staging.

Runs inside staging's core-api container, like the deploy smoke test (benchmarks/staging/run.sh):

    docker compose exec -T -e CREDITS=2000 [-e ACCOUNTS=a,b] core-api python - < top_up.py
"""

import asyncio
import os
import uuid

from repody_core.infra.uow import SqlUnitOfWork
from repody_core.schemas.credits import CreditGrantRequest


async def top_up(account: str, wanted: int) -> None:
    async with SqlUnitOfWork(is_platform_admin=True) as store:
        usage = await store.list_credit_usage(
            account_id=account, include_all=False, limit=1, offset=0
        )
        available = usage[0].available if usage else 0
        if available < wanted:
            await store.grant_credits(
                CreditGrantRequest(
                    account_id=account, amount=wanted - available, note="test plan run"
                ),
                request_key=f"test-plan-{uuid.uuid4()}",
                actor_sub="test-plan",
            )
        print(f"{account}: {max(available, wanted)} credits available", flush=True)


async def main() -> None:
    wanted = int(os.environ.get("CREDITS", "1000"))
    for account in os.environ.get("ACCOUNTS", "client-repody-test").split(","):
        await top_up(account.strip(), wanted)


asyncio.run(main())
