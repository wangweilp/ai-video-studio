import { useEffect, useState } from "react";
import { api } from "./api";

export function useResource<T>(url: string, refreshKey: string | number = 0) {
  const [result, setResult] = useState<{ url: string; value: T }>();
  const [error, setError] = useState<{ url: string; message: string }>();

  useEffect(() => {
    if (!url) return;
    const controller = new AbortController();
    api<T>(url, { signal: controller.signal }).then((value) => {
      if (controller.signal.aborted) return;
      setResult({ url, value });
      setError(undefined);
    }).catch((reason: Error) => {
      if (!controller.signal.aborted) setError({ url, message: reason.message });
    });
    return () => controller.abort();
  }, [url, refreshKey]);

  return { value: result?.url === url ? result.value : undefined, error: error?.url === url ? error.message : "" };
}
