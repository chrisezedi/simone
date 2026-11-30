/** Every board request gives up after this long, so a hung API counts as failed (spec, Offline). */
export const REQUEST_TIMEOUT_MS = 5000

/**
 * The query's own signal (cancelled when TanStack Query drops the request) combined with the
 * request timeout. The one place the timeout lives.
 *
 * The timeout is a plain `setTimeout` rather than `AbortSignal.timeout`, which runs on the
 * runtime's internal clock: test fake timers can't move it, so the connection-lost timing could
 * not be tested. It aborts with the same `TimeoutError` that `AbortSignal.timeout` would.
 */
export function withTimeout(
  signal: AbortSignal,
  ms: number = REQUEST_TIMEOUT_MS
): AbortSignal {
  const timeout = new AbortController()
  const timer = setTimeout(() => {
    timeout.abort(
      new DOMException(`The request took longer than ${ms} ms`, "TimeoutError")
    )
  }, ms)
  signal.addEventListener("abort", () => clearTimeout(timer), { once: true })
  return AbortSignal.any([signal, timeout.signal])
}
