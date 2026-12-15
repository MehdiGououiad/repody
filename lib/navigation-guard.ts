import { useEffect, useEffectEvent } from "react";

type LeaveGuard = () => Promise<boolean>;

let guard: LeaveGuard | null = null;

/** Whether the page has work that leaving would lose. */
export const isLeaveGuarded = () => guard !== null;

/** Ask the current page before leaving it: false keeps the user there. */
export const canLeave = async () => guard === null || (await guard());

/**
 * While `active`, the app's links and shortcuts ask `onLeave` before they leave the page, and the
 * browser asks before it closes the tab. The browser's Back button cannot be held.
 */
export function useLeaveGuard(active: boolean, onLeave: LeaveGuard) {
  const ask = useEffectEvent(onLeave);
  useEffect(() => {
    if (!active) return;
    const current: LeaveGuard = () => ask();
    guard = current;
    const onBeforeUnload = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", onBeforeUnload);
    return () => {
      if (guard === current) guard = null;
      window.removeEventListener("beforeunload", onBeforeUnload);
    };
  }, [active]);
}
