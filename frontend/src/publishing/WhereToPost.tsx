import { useId } from "react"

import type { PostAccountOut, PostOut } from "@/api/generated"
import type { Page } from "@/navigation"
import { PageLink } from "@/PageLink"

import { canBeTicked } from "./accountTicks"
import { DeliveryLine } from "./DeliveryLine"
import { platformName } from "./platforms"
import type { AccountTicks } from "./useAccountTicks"

/** The words in Simone's sentence that become a link to that page. */
const ACCOUNTS_PAGE_WORDS = "Connected accounts page"

type WhereToPostProps = {
  accounts: PostAccountOut[]
  ticks: AccountTicks
  /** Who can see the video on YouTube, as shown on screen. */
  privacy: PostOut["privacy"]
  /** The post is being sent: the ticks can't change. */
  locked: boolean
  /** Opens another page. Without it, a sentence about that page holds no link. */
  onOpenPage?: (page: Page) => void
}

/** "Where to post": each account with its tick box, or how posting there went. */
export function WhereToPost({
  accounts,
  ticks,
  privacy,
  locked,
  onOpenPage,
}: WhereToPostProps) {
  return (
    <fieldset className="flex flex-col gap-2">
      <legend className="mb-1 text-sm font-medium text-ink">
        Where to post
      </legend>
      <ul className="flex flex-col gap-3">
        {accounts.map((account) => (
          <li key={account.platform}>
            <AccountRow
              account={account}
              ticked={ticks.isTicked(account)}
              onTick={(ticked) => ticks.setTicked(account, ticked)}
              privacy={privacy}
              locked={locked}
              onOpenPage={onOpenPage}
            />
          </li>
        ))}
      </ul>
    </fieldset>
  )
}

type AccountRowProps = {
  account: PostAccountOut
  ticked: boolean
  onTick: (ticked: boolean) => void
  privacy: PostOut["privacy"]
  locked: boolean
  onOpenPage?: (page: Page) => void
}

function AccountRow({
  account,
  ticked,
  onTick,
  privacy,
  locked,
  onOpenPage,
}: AccountRowProps) {
  const notesId = useId()
  if (
    account.delivery_status === "posted" ||
    account.delivery_status === "posting"
  )
    return <AccountDelivery account={account} />
  const tickable = canBeTicked(account)
  return (
    <div className="flex flex-col items-start gap-1">
      {account.connection_status === "not_connected" ? (
        <span className="text-sm text-ink">
          {platformName(account.platform)}
        </span>
      ) : (
        <label className="flex items-center gap-2 text-sm text-ink">
          <input
            type="checkbox"
            checked={ticked}
            disabled={locked || !tickable}
            aria-describedby={notesId}
            onChange={(event) => onTick(event.target.checked)}
            className="size-4 accent-brand-ink"
          />
          <span>
            {platformName(account.platform)}{" "}
            <span className="text-ink-soft">{account.account_name}</span>
          </span>
        </label>
      )}
      <div
        id={notesId}
        aria-live="polite"
        className="flex flex-col gap-1 text-xs text-ink-soft empty:hidden"
      >
        {account.connection_problem !== null && (
          <p>
            <ConnectionProblem
              sentence={account.connection_problem}
              onOpenPage={onOpenPage}
            />
          </p>
        )}
        {account.connection_status !== "not_connected" &&
          account.cannot_post_reason !== null && (
            <p>{account.cannot_post_reason}</p>
          )}
        {tickable && account.platform === "instagram" && (
          <p>{sentenceForInstagramBeingPublic(ticked, privacy)}</p>
        )}
      </div>
      {account.delivery_status === "failed" && (
        <AccountDelivery account={account} />
      )}
    </div>
  )
}

function sentenceForInstagramBeingPublic(
  ticked: boolean,
  privacy: PostOut["privacy"]
): string {
  return ticked || privacy === "public"
    ? "Instagram posts are always public."
    : "Instagram posts are always public, so this was left unticked. Tick it to post there anyway."
}

/** How sending the video to this account went, once it was sent. */
function AccountDelivery({ account }: { account: PostAccountOut }) {
  const { platform, delivery_status, address, failure_reason } = account
  if (delivery_status === "not_posted") return null
  return (
    <DeliveryLine
      delivery={{ platform, status: delivery_status, address, failure_reason }}
      announced
    />
  )
}

/** Simone's sentence on what is missing, with a link where it names the Connected accounts page. */
function ConnectionProblem({
  sentence,
  onOpenPage,
}: {
  sentence: string
  onOpenPage?: (page: Page) => void
}) {
  const start = sentence.indexOf(ACCOUNTS_PAGE_WORDS)
  if (start === -1 || onOpenPage === undefined) return sentence
  return (
    <>
      {sentence.slice(0, start)}
      <PageLink
        page="connected-accounts"
        onNavigate={onOpenPage}
        className="text-ink underline underline-offset-2"
      >
        {ACCOUNTS_PAGE_WORDS}
      </PageLink>
      {sentence.slice(start + ACCOUNTS_PAGE_WORDS.length)}
    </>
  )
}
