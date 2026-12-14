"use client";

import { mutationOptions, type QueryState, useMutation, useQuery } from "@tanstack/react-query";
import { useEffect, useState, useSyncExternalStore } from "react";
import { useSubmissionIntent } from "@/lib/hooks/use-submission-intent";
import { ApiError, isTransientApiError } from "@/lib/api/api-error";
import {
  getGetFraudScanJobQueryOptions,
  submitFraudScan,
} from "@/lib/api/generated/core/fraud/fraud";
import type { BodySubmitFraudScan, FraudScanJobResponse } from "@/lib/api/generated/core/model";

const SUBMIT_TIMEOUT_MS = 120_000;
const WAIT_TIMEOUT_MS = 5 * 60_000;
const MAX_POLL_MS = 5_000;
const ACTIVE_SCAN_SLOT = "repody.activeFraudScan";

const activeScanListeners = new Set<() => void>();

function notifyActiveScan() {
  for (const listener of activeScanListeners) listener();
}

function subscribeActiveScan(listener: () => void) {
  activeScanListeners.add(listener);
  return () => {
    activeScanListeners.delete(listener);
  };
}

/** Keep only the opaque accepted scan ID so the tab can resume polling after reload. */
export function readActiveFraudScan(): string | null {
  if (typeof window === "undefined") return null;
  return sessionStorage.getItem(ACTIVE_SCAN_SLOT);
}

export function writeActiveFraudScan(jobId: string | null): void {
  if (typeof window === "undefined") return;
  if (jobId) {
    sessionStorage.setItem(ACTIVE_SCAN_SLOT, jobId);
  } else {
    sessionStorage.removeItem(ACTIVE_SCAN_SLOT);
  }
  notifyActiveScan();
}

type ScanRequest = { body: BodySubmitFraudScan; idempotencyKey: string };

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
  return Math.min(1_000 * 2 ** state.dataUpdateCount, MAX_POLL_MS);
}

/**
 * A Fraud Shield scan: the upload (`POST /v1/fraud/scans`), then its job, polled with TanStack
 * Query's `refetchInterval` until it ends. `analysisId` is set once the report exists.
 */
export function useFraudScan(open: boolean) {
  const intent = useSubmissionIntent("repody.pendingFraudScan");
  const savedJobId = useSyncExternalStore(subscribeActiveScan, readActiveFraudScan, () => null);
  const [trackingSince, setTrackingSince] = useState(() => Date.now());
  const submit = useMutation({
    ...fraudScanMutationOptions,
    onSuccess: (data) => {
      intent.clear();
      setTrackingSince(Date.now());
      writeActiveFraudScan(!data.analysis_id && isActive(data) ? data.id : null);
    },
  });
  const jobId = submit.data?.id ?? savedJobId ?? "";
  const restored = !submit.data && Boolean(savedJobId);
  const submittedAt = Math.max(submit.submittedAt, trackingSince);

  const job = useQuery({
    ...getGetFraudScanJobQueryOptions(jobId),
    enabled: open && jobId !== "",
    initialData: submit.data,
    initialDataUpdatedAt: submit.data ? submittedAt : undefined,
    staleTime: 0,
    refetchOnReconnect: "always",
    retry: (failures, error) => failures < 3 && isTransientApiError(error),
    refetchInterval: (query) => fraudScanPollInterval(query.state, submittedAt),
  });

  useEffect(() => {
    if (open && restored && job.isError && !isTransientApiError(job.error)) {
      writeActiveFraudScan(null);
    }
  }, [open, restored, job.isError, job.error]);

  const ended = !isActive(job.data);
  const analysisId = job.data?.analysis_id ?? null;

  let error: Error | null = submit.error;
  if (!error && job.isError && !isTransientApiError(job.error)) error = job.error;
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
      setTrackingSince(Date.now());
      void job.refetch();
      return;
    }
    const idempotencyKey = intent.claim();
    if (idempotencyKey) {
      writeActiveFraudScan(null);
      submit.mutate({ body, idempotencyKey });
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
