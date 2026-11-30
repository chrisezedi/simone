import {
  CircleCheck,
  CircleQuestionMark,
  CircleX,
  LoaderCircle,
  TriangleAlert,
} from "lucide-react"

import { cn } from "@/lib/utils"

import type { IconName } from "./cardDisplay"

/** The state's icon; decorative, because the badge word next to it says the same thing. */
export function StateIcon({
  name,
  className,
}: {
  name: IconName
  className?: string
}) {
  const shared = {
    "aria-hidden": true,
    "data-testid": `icon-${name}`,
    strokeWidth: 2.25,
  }
  const iconClass = cn("size-4 shrink-0", className)
  switch (name) {
    case "spinner":
      // Spins only for viewers who haven't asked for reduced motion.
      return (
        <LoaderCircle
          {...shared}
          className={cn(iconClass, "motion-safe:animate-spin")}
        />
      )
    case "cross":
      return <CircleX {...shared} className={iconClass} />
    case "warning":
      return <TriangleAlert {...shared} className={iconClass} />
    case "check":
      return <CircleCheck {...shared} className={iconClass} />
    case "question":
      return <CircleQuestionMark {...shared} className={iconClass} />
  }
}
