import { useRef } from "react"
import { useQuery } from "@tanstack/react-query"
import { ArrowLeft } from "lucide-react"

import { connectedAccountsQueryOptions } from "@/api/connectedAccounts"
import { Button } from "@/components/ui/button"
import { Skeleton } from "@/components/ui/skeleton"
import { sendThisTabTo } from "@/browserAddress"
import { PageLink } from "@/PageLink"
import type { Page } from "@/navigation"

import { InstagramAccountDetails } from "./InstagramAccountDetails"
import { CONNECTED_SENTENCE_TEXT } from "./loginResult"
import { ComingLaterRow, PlatformRow } from "./PlatformRow"
import { useLoginSentence } from "./useLoginSentence"
import { YouTubeAccountDetails } from "./YouTubeAccountDetails"

type ConnectedAccountsPageProps = {
  onNavigate: (page: Page) => void
  /** Sends this tab to Google's login. Replaced in tests, which can't leave the page. */
  sendTabTo?: (address: string) => void
}

/**
 * The Connected accounts page: one row per platform, YouTube first. It asks Simone for the
 * accounts every time it opens and the window regains focus, and shows the result of a login
 * that just finished (read once from the address) in a status region.
 */
export function ConnectedAccountsPage({
  onNavigate,
  sendTabTo = sendThisTabTo,
}: ConnectedAccountsPageProps) {
  const accounts = useQuery(connectedAccountsQueryOptions())
  const { sentence, say: sayInStatusRegion } = useLoginSentence()
  // "Connected." stops being true when the login runs out or another tab disconnects.
  const noLongerConnected =
    accounts.data !== undefined && accounts.data.youtube.state !== "connected"
  const loginSentence =
    sentence?.text === CONNECTED_SENTENCE_TEXT && noLongerConnected
      ? null
      : sentence
  const youTubeHeadingRef = useRef<HTMLHeadingElement>(null)

  return (
    <div className="mx-auto flex w-full max-w-3xl flex-col gap-5 px-4 py-5 sm:gap-6 sm:px-8 sm:py-8">
      <header className="flex flex-col gap-3 border-b border-hairline pb-5">
        <PageLink
          page="board"
          onNavigate={onNavigate}
          className="inline-flex items-center gap-1.5 self-start rounded-md text-sm text-ink-soft outline-none hover:text-ink hover:underline focus-visible:ring-[3px] focus-visible:ring-ring/40"
        >
          <ArrowLeft aria-hidden="true" className="size-4" />
          Back to the board
        </PageLink>
        <h1
          tabIndex={-1}
          className="font-serif text-[1.75rem] leading-none font-medium tracking-[-0.015em] text-ink outline-none"
        >
          Connected accounts
        </h1>
      </header>
      {/* Always on the page, so the sentence is announced when it appears. While empty it is taken
          out of the layout (empty:absolute), so it doesn't leave a gap under the heading. */}
      <div
        role="status"
        className={
          loginSentence?.isProblem === true
            ? "text-sm text-failed-ink empty:absolute"
            : "text-sm text-ink empty:absolute"
        }
      >
        {loginSentence?.text}
      </div>
      {accounts.data === undefined ? (
        accounts.isError ? (
          <CouldntReachSimone onTryAgain={() => void accounts.refetch()} />
        ) : (
          <LoadingAccounts />
        )
      ) : (
        <ul className="flex flex-col gap-3">
          <PlatformRow name="YouTube" headingRef={youTubeHeadingRef}>
            <YouTubeAccountDetails
              youtube={accounts.data.youtube}
              sendTabTo={sendTabTo}
              sayInStatusRegion={sayInStatusRegion}
              headingToFocus={youTubeHeadingRef}
            />
          </PlatformRow>
          <PlatformRow name="Instagram">
            <InstagramAccountDetails instagram={accounts.data.instagram} />
          </PlatformRow>
          <ComingLaterRow name="TikTok" />
          <ComingLaterRow name="Facebook" />
        </ul>
      )}
    </div>
  )
}

function LoadingAccounts() {
  return (
    <div aria-busy="true" className="flex flex-col gap-3">
      <span className="sr-only">Loading connected accounts…</span>
      <Skeleton className="h-24 w-full rounded-lg bg-hairline motion-reduce:animate-none" />
      <Skeleton className="h-16 w-full rounded-lg bg-hairline motion-reduce:animate-none" />
    </div>
  )
}

function CouldntReachSimone({ onTryAgain }: { onTryAgain: () => void }) {
  return (
    <div className="flex flex-col items-start gap-3 rounded-lg border border-hairline bg-surface px-4 py-4">
      <p role="alert" className="text-sm text-failed-ink">
        Couldn't reach Simone. Check that it is running, then try again.
      </p>
      <Button type="button" variant="outline" size="sm" onClick={onTryAgain}>
        Try again
      </Button>
    </div>
  )
}
