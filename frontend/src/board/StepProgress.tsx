import type { CardStep } from "@/api/generated"

/**
 * A running card's progress: what Simone is doing, how far along she is, and a bar.
 * `progressSentence` says the same in one sentence: screen readers get it while a step runs, and
 * everyone sees it before the first step ("Waiting to start").
 */
export function StepProgress({
  step,
  progressSentence,
}: {
  step: CardStep | null
  progressSentence: string
}) {
  const percentDone = step === null ? 0 : (step.number / step.total) * 100
  return (
    <span className="block w-full text-xs text-ink">
      {step === null ? (
        <span className="font-medium">{progressSentence}</span>
      ) : (
        <>
          <span className="sr-only">{progressSentence}</span>
          <span aria-hidden="true" className="flex justify-between gap-2">
            <span className="font-medium">{step.label}</span>
            <span className="text-ink-soft tabular-nums">
              {step.number}/{step.total}
            </span>
          </span>
        </>
      )}
      <span
        aria-hidden="true"
        className="mt-1.5 block h-1 overflow-hidden rounded-full bg-quiet-grey-strong"
      >
        <span
          data-testid="step-progress-bar"
          className="block h-full rounded-full bg-progress motion-safe:transition-[width] motion-safe:duration-500"
          style={{ width: `${percentDone}%` }}
        />
      </span>
    </span>
  )
}
