import { useEffect } from "react";

export function useShotFocus(prefix: string, shotId: string | undefined, ready: boolean) {
  useEffect(() => {
    if (!shotId || !ready) return;
    const row = document.getElementById(`${prefix}-${shotId}`);
    row?.scrollIntoView({ block: "center", behavior: "instant" });
    row?.focus({ preventScroll: true });
  }, [prefix, shotId, ready]);
}
