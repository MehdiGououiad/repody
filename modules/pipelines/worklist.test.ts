import { describe, expect, test } from "bun:test";
import { caseAfter, caseHref, readWorklist, worklistSearch } from "./worklist";

describe("case list address", () => {
  test("keeps the tab, the search and the page", () => {
    const list = { filter: "resolved", query: "Société & fils", page: 3 } as const;
    expect(readWorklist(new URLSearchParams(worklistSearch(list)))).toEqual(list);
  });

  test("opens the next case from the list, and stops at its end", () => {
    const items = [{ id: "a" }, { id: "b" }];
    expect(caseAfter(items, "a")?.id).toBe("b");
    expect(caseAfter(items, "b")).toBeUndefined();
    expect(caseAfter(items, "decided")?.id).toBe("a");
    expect(caseHref({ id: "a", approval_id: "apr-1" }, "show=resolved&page=2")).toBe(
      "/cases/a?approvalId=apr-1&list=show%3Dresolved%26page%3D2",
    );
  });

  test("says nothing of a plain list and ignores what it does not know", () => {
    expect(worklistSearch({ filter: "all", query: "", page: 1 })).toBe("");
    expect(readWorklist(new URLSearchParams("show=toString&page=-2&new=1"))).toEqual({
      filter: "all",
      query: "",
      page: 1,
    });
  });
});
