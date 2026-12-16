/** Requests sent at once: enough for a pile of files, few enough for one person's share of Core. */
const AT_ONCE = 3;

export type LaunchFailure<T> = { item: T; error: unknown };

/** Launch every item on its own: one that is refused stops none of the others. */
export async function launchEach<T>(
  items: readonly T[],
  launch: (item: T) => Promise<unknown>,
  onSettled?: (done: number) => void,
): Promise<LaunchFailure<T>[]> {
  const waiting = [...items];
  const failures = new Map<T, unknown>();
  let done = 0;
  async function work() {
    for (let item = waiting.shift(); item !== undefined; item = waiting.shift()) {
      try {
        await launch(item);
      } catch (error) {
        failures.set(item, error);
      }
      done += 1;
      onSettled?.(done);
    }
  }
  await Promise.all(Array.from({ length: AT_ONCE }, work));
  return items.flatMap((item) => (failures.has(item) ? [{ item, error: failures.get(item) }] : []));
}
