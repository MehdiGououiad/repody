# ruff: noqa: T201 - a script: it reports on stdout
"""End-of-day checks for the production-day replay (docs/testing/end-to-end.md, section 9).

Runs inside staging's core-api container as the platform (read-only checks, nothing is written):

    docker compose exec -T -e SINCE=2026-12-09T10:00:00Z -e ACCOUNTS=a,b,c core-api python - < replay_checks.py

Prints one JSON object:
- runs by status, and every run of the day not in a final state;
- credits: IDP extraction stages against extraction charges, pipeline by pipeline, both ways
  (a charge without a finished extraction, an extraction without a charge), and any charge counted twice;
- credit reservations still open;
- the audit hash chain, verified end to end.
"""

import asyncio
import json
import os
from datetime import datetime

from sqlalchemy import text

from repody_core.app import approvals as app_approvals
from repody_core.infra.uow import SqlUnitOfWork

FINAL = ("done", "rejected", "failed", "cancelled")

QUERIES = {
    "runs_by_status": """
        select kind, status, count(*) as runs from pipeline_runs
        where created_at >= :since and account_id = any(:accounts)
        group by kind, status order by kind, status""",
    "not_final": """
        select id, kind, status, created_at from pipeline_runs
        where created_at >= :since and account_id = any(:accounts)
          and status not in ('done', 'rejected', 'failed', 'cancelled')""",
    "extraction_without_charge": """
        select s.pipeline_run_id, s.stage_index, s.status, p.status as run_status
        from pipeline_stage_results s join pipeline_runs p on p.id = s.pipeline_run_id
        where p.created_at >= :since and p.account_id = any(:accounts) and s.stage_kind like '%idp%'
          and not exists (select 1 from credit_entries c where c.pipeline_id = s.pipeline_run_id
                          and c.stage_index = s.stage_index and c.kind = 'extraction')""",
    "charge_without_extraction": """
        select c.pipeline_id, c.stage_index, c.amount, p.status as run_status
        from credit_entries c join pipeline_runs p on p.id = c.pipeline_id
        where p.created_at >= :since and p.account_id = any(:accounts) and c.kind = 'extraction'
          and not exists (select 1 from pipeline_stage_results s where s.pipeline_run_id = c.pipeline_id
                          and s.stage_index = c.stage_index)""",
    "charged_twice": """
        select c.pipeline_id, c.stage_index, count(*) from credit_entries c
        join pipeline_runs p on p.id = c.pipeline_id
        where p.created_at >= :since and p.account_id = any(:accounts) and c.kind = 'extraction'
        group by c.pipeline_id, c.stage_index having count(*) > 1""",
    "charges": """
        select c.account_id, count(*) as entries, -sum(c.amount) as credits from credit_entries c
        join pipeline_runs p on p.id = c.pipeline_id
        where p.created_at >= :since and p.account_id = any(:accounts) and c.kind = 'extraction'
        group by c.account_id""",
    "open_reservations": """
        select r.pipeline_id, r.stage_index, r.amount, p.status as run_status
        from credit_reservations r join pipeline_runs p on p.id = r.pipeline_id
        where r.account_id = any(:accounts)""",
    "stage_results_by_kind": """
        select s.stage_kind, s.status, count(*) from pipeline_stage_results s
        join pipeline_runs p on p.id = s.pipeline_run_id
        where p.created_at >= :since and p.account_id = any(:accounts)
        group by s.stage_kind, s.status order by 1, 2""",
}


async def main() -> None:
    since = datetime.fromisoformat(os.environ["SINCE"])
    accounts = os.environ["ACCOUNTS"].split(",")
    report: dict[str, object] = {"since": since.isoformat(), "accounts": accounts}
    async with SqlUnitOfWork(is_platform_admin=True) as store:
        session = store._session
        for name, sql in QUERIES.items():
            rows = await session.execute(text(sql), {"since": since, "accounts": accounts})
            report[name] = [dict(row._mapping) for row in rows]
        await session.rollback()
        verified = await app_approvals.verify_stored_audit_chain(store)
        report["audit_chain"] = verified.model_dump()
    print(json.dumps(report, default=str, indent=1))


asyncio.run(main())
