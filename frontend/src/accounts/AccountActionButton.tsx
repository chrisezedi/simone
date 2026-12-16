import { LoaderCircle } from "lucide-react"

import { Button } from "@/components/ui/button"

type AccountActionButtonProps = {
  label: string
  /** The label of the button working now, if any: every button waits while one works. */
  workingButtonLabel: string | null
  onPress: (label: string) => void
  variant?: "default" | "outline"
  /** The id of the failure line, so a screen reader reads it with the button. */
  describedBy?: string
}

/** One button of a platform row. Off while any action of the row works; spins if it is the one. */
export function AccountActionButton({
  label,
  workingButtonLabel,
  onPress,
  variant = "outline",
  describedBy,
}: AccountActionButtonProps) {
  return (
    <Button
      type="button"
      variant={variant}
      size="sm"
      disabled={workingButtonLabel !== null}
      aria-describedby={describedBy}
      onClick={() => onPress(label)}
    >
      {workingButtonLabel === label && (
        <LoaderCircle
          aria-hidden="true"
          data-testid="account-spinner"
          className="motion-safe:animate-spin"
        />
      )}
      {label}
    </Button>
  )
}
