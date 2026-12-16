import type { ListCasesParams } from "@/lib/api/generated/core/model";
import type { CaseStatus, CaseSummaryItem } from "./types";

export const PAGE_SIZE = 25;

/** The case states each tab of the list shows. */
const WORKLIST_STATUSES = {
  all: undefined,
  waiting_maker: ["waiting_maker"],
  waiting_checker: ["waiting_checker"],
  resolved: ["approved", "rejected", "completed", "failed"],
} satisfies Record<string, CaseStatus[] | undefined>;

export type WorklistFilter = keyof typeof WORKLIST_STATUSES;

/** What the case list shows. */
export type Worklist = { filter: WorklistFilter; query: string; page: number };

const isFilter = (value: string | null): value is WorklistFilter =>
  value !== null && Object.hasOwn(WORKLIST_STATUSES, value);

export function readWorklist(params: Pick<URLSearchParams, "get">): Worklist {
  const filter = params.get("show");
  const page = Number(params.get("page"));
  return {
    filter: isFilter(filter) ? filter : "all",
    query: params.get("q") ?? "",
    page: Number.isInteger(page) && page > 1 ? page : 1,
  };
}

/** The address of a list, without what is as usual. */
export function worklistSearch({ filter, query, page }: Worklist): string {
  const params = new URLSearchParams();
  if (filter !== "all") params.set("show", filter);
  if (query) params.set("q", query);
  if (page > 1) params.set("page", String(page));
  return params.toString();
}

export function worklistParams({ filter, query, page }: Worklist): ListCasesParams {
  return {
    status: WORKLIST_STATUSES[filter],
    q: query || undefined,
    limit: PAGE_SIZE,
    offset: (page - 1) * PAGE_SIZE,
  };
}

/** The case to open after `id`: the one below it, or the first when `id` left the list. */
export function caseAfter<T extends { id: string }>(
  items: readonly T[],
  id: string,
): T | undefined {
  return items[items.findIndex((item) => item.id === id) + 1];
}

/** A case opened from a list: `list` leads back to it, and to the case after this one. */
export function caseHref(item: Pick<CaseSummaryItem, "id" | "approval_id">, list: string): string {
  const params = new URLSearchParams();
  if (item.approval_id) params.set("approvalId", item.approval_id);
  if (list) params.set("list", list);
  const search = params.toString();
  return `/cases/${encodeURIComponent(item.id)}${search ? `?${search}` : ""}`;
}
