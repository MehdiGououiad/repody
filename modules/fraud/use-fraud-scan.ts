"use client";

import { mutationOptions, type QueryState, useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { useSubmissionIntent } from "@/lib/hooks/use-submission-intent";
import { ApiError } from "@/lib/api/api-error";
import {
  getGetFraudScanJobQueryOptions,
  submitFraudScan,
} from "@/lib/api/generated/core/fraud/fraud";
import type { BodySubmitFraudScan, FraudScanJobResponse } from "@/lib/api/generated/core/model";

const SUBMIT_TIMEOUT_MS = 120_000;
const WAIT_TIMEOUT_MS = 5 * 60_000;
const MAX_POLL_MS = 5_000;

type ScanRequest = { body: BodySubmitFraudScan; idempotencyKey: string };

function isActive(job: FraudScanJobResponse | undefined): boolean {
  return job === undefined || job.status === "queued" || job.status === "running";
}

/** 429, 5xx or a dropped connection: worth asking again. */
function isTransient(error: unknown): boolean {
  if (!(error instanceof ApiError)) return true;
  return error.status === 429 || error.status >= 500;
}

function waitedTooLong(state: Pick<QueryState, "dataUpdatedAt" | "errorUpdatedAt">, since: number) {
  return Math.max(state.dataUpdatedAt, state.errorUpdatedAt) - since >= WAIT_TIMEOUT_MS;
}

/** The upload, sent once more with the same Idempotency-Key when the connection drops. */
export const fraudScanMutationOptions = mutationOptions({
  mutationFn: ({ body, idempotencyKey }: ScanRequest) =>
    submitFraudScan(body, {
      headers: { "Idempotency-Key": idempotencyKey },
      signal: AbortSignal.timeout(SUBMIT_TIMEOUT_MS),
    }),
  retry: (failures, error) => failures < 1 && !(error instanceof ApiError),
});

/** Ask again in 1, 2, 4 then every 5 s while the job runs, and stop 5 minutes after the upload. */
export function fraudScanPollInterval(
  state: QueryState<FraudScanJobResponse, unknown>,
  submittedAt: number,
): number | false {
  if (state.error && !isTransient(state.error)) return false;
  if (!isActive(state.data) || waitedTooLong(state, submittedAt)) return false;
  return Math.min(1_000 * 2 ** state.dataUpdateCount, MAX_POLL_MS);
}

/**
 * A Fraud Shield scan: the upload (`POST /v1/fraud/scans`), then its job, polled with TanStack
 * Query's `refetchInterval` until it ends. `analysisId` is set once the report exists.
 */
export function useFraudScan(open: boolean) {
  const intent = useSubmissionIntent("repody.pendingFraudScan");
  const [reconnectedAt, setReconnectedAt] = useState(0);
  const submit = useMutation({ ...fraudScanMutationOptions, onSuccess: intent.clear });
  const jobId = submit.data?.id ?? "";
  const submittedAt = Math.max(submit.submittedAt, reconnectedAt);

  const job = useQuery({
    ...getGetFraudScanJobQueryOptions(jobId),
    enabled: open && jobId !== "",
    initialData: submit.data,
    initialDataUpdatedAt: submittedAt,
    staleTime: 0,
    retry: (failures, error) => failures < 3 && isTransient(error),
    refetchInterval: (query) => fraudScanPollInterval(query.state, submittedAt),
  });

  const ended = !isActive(job.data);
  const analysisId = job.data?.analysis_id ?? null;

  let error: Error | null = submit.error;
  if (!error && job.isError && !isTransient(job.error)) error = job.error;
  if (!error && !ended && waitedTooLong(job, submittedAt)) {
    error = new Error("The scan status could not be confirmed.");
  }
  if (!error && ended && !analysisId) {
    const detail =
      job.data?.status === "cancelled" ? "The scan was cancelled." : "The scan failed.";
    error = new Error(job.data?.error ?? detail);
  }

  const reconnect = jobId !== "" && !ended && error !== null;

  function start(body: BodySubmitFraudScan) {
    if (reconnect) {
      setReconnectedAt(Date.now());
      void job.refetch();
      return;
    }
    const idempotencyKey = intent.claim();
    if (idempotencyKey) submit.mutate({ body, idempotencyKey });
  }

  return {
    start,
    reconnect,
    pending: Boolean(intent.pendingKey) && !submit.isPending,
    separate() {
      intent.clear();
      submit.reset();
    },
    reset: submit.reset,
    running: submit.isPending || (jobId !== "" && !ended && error === null),
    analysisId,
    error,
  };
}
