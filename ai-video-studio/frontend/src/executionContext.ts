import { createContext, useContext } from "react";
import type { ExecutionTarget } from "./execution";

export const ExecutionContext = createContext<((target: ExecutionTarget) => void) | null>(null);

export function useOpenExecution() {
  return useContext(ExecutionContext);
}
