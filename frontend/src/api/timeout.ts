/** Every board request gives up after this long, so a hung API counts as failed (spec, Offline). */
export const REQUEST_TIMEOUT_MS = 5000

/**
 * The query's own signal (cancelled when TanStack Query drops the request) combined with the
 * request timeout. The one place the timeout lives.
 */
export function withTimeout(
  signal: AbortSignal,
  ms: number = REQUEST_TIMEOUT_MS
): AbortSignal {
  return AbortSignal.any([signal, AbortSignal.timeout(ms)])
}
