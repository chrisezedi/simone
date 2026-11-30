import {
  CircleCheck,
  CircleQuestionMark,
  CircleX,
  LoaderCircle,
  TriangleAlert,
} from "lucide-react"

import type { IconName } from "./cardDisplay"

const ICON_CLASS = "size-4 shrink-0"

/** The state's icon; decorative, because the badge word next to it says the same thing. */
export function StateIcon({ name }: { name: IconName }) {
  const shared = { "aria-hidden": true, "data-testid": `icon-${name}` }
  switch (name) {
    case "spinner":
      // Spins only for viewers who haven't asked for reduced motion.
      return (
        <LoaderCircle
          {...shared}
          className={`${ICON_CLASS} motion-safe:animate-spin`}
        />
      )
    case "cross":
      return <CircleX {...shared} className={ICON_CLASS} />
    case "warning":
      return <TriangleAlert {...shared} className={ICON_CLASS} />
    case "check":
      return <CircleCheck {...shared} className={ICON_CLASS} />
    case "question":
      return <CircleQuestionMark {...shared} className={ICON_CLASS} />
  }
}
