import { useEffect, useState } from "react"

import { removeLoginFromAddress } from "@/navigation"

import {
  isProblemResult,
  loginSentenceFor,
  readLoginResult,
} from "./loginResult"

export type LoginSentence = { text: string; isProblem: boolean }

export type LoginSentenceState = {
  /** What the status region says now, or null for nothing. */
  sentence: LoginSentence | null
  /** Replaces what the status region says; null clears it. */
  say: (sentence: LoginSentence | null) => void
}

/**
 * The sentence for the login result Google's return left in the address, or null. It is read
 * once when the page opens (reading has no side effect, so React StrictMode's second run sees
 * the same address) and the result is then taken out of the address, so a reload says nothing.
 */
export function useLoginSentence(): LoginSentenceState {
  const [sentence, say] = useState<LoginSentence | null>(() => {
    const result = readLoginResult(window.location.search)
    const text = result === null ? null : loginSentenceFor(result)
    return result === null || text === null
      ? null
      : { text, isProblem: isProblemResult(result) }
  })

  useEffect(() => {
    removeLoginFromAddress()
  }, [])

  return { sentence, say }
}
