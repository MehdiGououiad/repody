import { describe, expect, test } from "bun:test";
import { launchEach } from "./launch-each";

describe("launchEach", () => {
  test("launches every item once and reports the refused ones in order", async () => {
    const launched: number[] = [];
    const progress: number[] = [];
    let active = 0;
    let most = 0;
    const failures = await launchEach(
      [1, 2, 3, 4, 5, 6, 7, 8],
      async (item) => {
        launched.push(item);
        most = Math.max(most, (active += 1));
        await new Promise((resolve) => setTimeout(resolve, 1));
        active -= 1;
        if (item === 2 || item === 7) throw new Error(`no ${item}`);
      },
      (done) => progress.push(done),
    );
    expect(launched.toSorted()).toEqual([1, 2, 3, 4, 5, 6, 7, 8]);
    expect(failures.map(({ item }) => item)).toEqual([2, 7]);
    expect(progress).toEqual([1, 2, 3, 4, 5, 6, 7, 8]);
    expect(most).toBe(3);
  });

  test("does nothing without items", async () => {
    expect(await launchEach([], () => Promise.reject(new Error("never")))).toEqual([]);
  });
});
