import { useContext } from "react"

import { PublishFlowContext, type PublishFlow } from "./PublishFlowContext"

/** The board's Publish flow, for what is shown on a panel; only the board page provides it. */
export function usePublishFlowFromBoard(): PublishFlow {
  const flow = useContext(PublishFlowContext)
  if (flow === null)
    throw new Error("Publish needs the board page's PublishFlowContext")
  return flow
}
