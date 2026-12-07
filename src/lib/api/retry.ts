import { ApiError } from "./client";

/** Retry transient network/cold-start errors without retrying client 4xx errors. */
export function shouldRetryQuery(failureCount: number, error: unknown): boolean {
  if (error instanceof ApiError) {
    if (error.status >= 400 && error.status < 500) {
      return false;
    }
    if (error.status === 0 || error.status === 502 || error.status === 503 || error.status === 504) {
      return failureCount < 3;
    }
    return failureCount < 1;
  }
  return failureCount < 2;
}

/** Exponential retry backoff (1.5s, 3s, 6s) capped at 8s for Render cold starts. */
export function queryRetryDelay(attemptIndex: number): number {
  return Math.min(1500 * 2 ** attemptIndex, 8000);
}
