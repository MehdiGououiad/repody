"use client";

import { mutationOptions, type QueryState, useMutation, useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { useSessionSlot, writeSessionSlot } from "@/lib/hooks/use-session-storage";
import { useSubmissionIntent } from "@/lib/hooks/use-submission-intent";
import { ApiError, isTransientApiError } from "@/lib/api/api-error";
import {
  getFraudScanJob,
  getGetFraudScanJobQueryOptions,
  submitFraudScan,
} from "@/lib/api/generated/core/fraud/fraud";
import type { BodySubmitFraudScan, FraudScanJobResponse } from "@/lib/api/generated/core/model";

const SUBMIT_TIMEOUT_MS = 120_000;
const WAIT_TIMEOUT_MS = 5 * 60_000;
const MAX_POLL_MS = 5_000;
const ACTIVE_SCAN_SLOT = "repody.activeFraudScan";

/** Keep only the opaque accepted scan ID so the tab can resume polling after reload. */
export function writeActiveFraudScan(jobId: string | null): void {
  writeSessionSlot(ACTIVE_SCAN_SLOT, jobId);
}

type ScanRequest = { body: BodySubmitFraudScan; idempotencyKey: string; recovering: boolean };

function isActive(job: FraudScanJobResponse | undefined): boolean {
  return job === undefined || job.status === "queued" || job.status === "running";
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
  if (state.error && !isTransientApiError(state.error)) return false;
  if (!isActive(state.data) || waitedTooLong(state, submittedAt)) return false;
  const attempts = state.dataUpdateCount + (state.errorUpdateCount ?? 0);
  return Math.min(1_000 * 2 ** attempts, MAX_POLL_MS);
}

/**
 * A Fraud Shield scan: the upload (`POST /v1/fraud/scans`), then its job, polled with TanStack
 * Query's `refetchInterval` until it ends. `analysisId` is set once the report exists.
 */
export function useFraudScan(open: boolean) {
  const intent = useSubmissionIntent("repody.pendingFraudScan");
  const savedJobId = useSessionSlot(ACTIVE_SCAN_SLOT);
  const [tracking, setTracking] = useState<{ jobId: string | null; since: number }>({
    jobId: null,
    since: 0,
  });
  const submit = useMutation({
    ...fraudScanMutationOptions,
    onSuccess: (data) => {
      intent.clear();
      setTracking({ jobId: data.id, since: Date.now() });
      writeActiveFraudScan(!data.analysis_id && isActive(data) ? data.id : null);
    },
    onError: (err, { recovering }) => {
      if (!recovering && !isTransientApiError(err)) intent.clear();
    },
  });
  const jobId = submit.data?.id ?? savedJobId ?? "";
  const restored = !submit.data && Boolean(savedJobId);
  const trackingSince = tracking.jobId === jobId ? tracking.since : 0;
  const submittedAt = Math.max(submit.submittedAt, trackingSince);

  const job = useQuery({
    ...getGetFraudScanJobQueryOptions(jobId),
    queryFn: ({ signal }) => {
      // Start the recovery deadline before the first request, even if it fails.
      const since = Date.now();
      setTracking((current) => (current.jobId === jobId ? current : { jobId, since }));
      return getFraudScanJob(jobId, { signal });
    },
    enabled: open && jobId !== "",
    initialData: submit.data,
    initialDataUpdatedAt: submit.data ? submittedAt : undefined,
    staleTime: 0,
    refetchOnReconnect: "always",
    retry: (failures, error) => failures < 3 && isTransientApiError(error),
    refetchInterval: (query) =>
      submittedAt ? fraudScanPollInterval(query.state, submittedAt) : 1_000,
  });

  const ended = !isActive(job.data);
  const analysisId = job.data?.analysis_id ?? null;

  useEffect(() => {
    if (!open || !restored) return;
    const permanentError = job.isError && !isTransientApiError(job.error);
    if (permanentError || (ended && !analysisId)) {
      writeActiveFraudScan(null);
    }
  }, [open, restored, job.isError, job.error, ended, analysisId]);

  let error: Error | null = submit.error;
  if (!error && job.isError && !isTransientApiError(job.error)) error = job.error;
  if (!error && !ended && submittedAt > 0 && waitedTooLong(job, submittedAt)) {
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
      setTracking({ jobId, since: Date.now() });
      void job.refetch();
      return;
    }
    const idempotencyKey = intent.claim();
    if (idempotencyKey) {
      writeActiveFraudScan(null);
      submit.mutate({ body, idempotencyKey, recovering: Boolean(intent.pendingKey) });
    }
  }

  function reset() {
    writeActiveFraudScan(null);
    submit.reset();
  }

  return {
    start,
    reconnect,
    restored,
    pending: Boolean(intent.pendingKey) && !submit.isPending,
    separate() {
      intent.clear();
      writeActiveFraudScan(null);
      submit.reset();
    },
    reset,
    running: submit.isPending || (jobId !== "" && !ended && error === null),
    analysisId,
    error,
  };
}
