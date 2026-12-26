import { useId } from "react"

import type { PostOut } from "@/api/generated"
import { Input } from "@/components/ui/input"
import { Textarea } from "@/components/ui/textarea"
import { cn } from "@/lib/utils"

import {
  TITLE_LIMIT,
  characterCount,
  descriptionCount,
  isEmptyTitle,
} from "./postFieldRules"
import type { PostFieldSaver } from "./usePostFieldSaver"

const PRIVACY_CHOICES: ReadonlyArray<{
  value: PostOut["privacy"]
  label: string
}> = [
  { value: "public", label: "Public" },
  { value: "unlisted", label: "Unlisted" },
  { value: "private", label: "Private" },
]

type PostDraftFieldsProps = {
  post: PostOut
  saver: PostFieldSaver
  /** Nothing can be edited now: a draft is being written, or the post is on its way. */
  locked: boolean
  /** YouTube has the video: a new choice here would change nothing there. */
  privacyIsSettled: boolean
  /** The longest description the ticked accounts take. */
  descriptionLimit: number
  /** False when YouTube isn't ticked: no other platform takes a title. */
  titleIsNeeded: boolean
  onPrivacyChosen: (privacy: PostOut["privacy"]) => void
}

/** The title, the description with its fixed credits line, and who can see the video. */
export function PostDraftFields({
  post,
  saver,
  locked,
  privacyIsSettled,
  descriptionLimit,
  titleIsNeeded,
  onPrivacyChosen,
}: PostDraftFieldsProps) {
  const ids = useId()
  const privacyLocked = locked || privacyIsSettled
  const titleMayStayEmpty = !titleIsNeeded && isEmptyTitle(saver.shown.title)
  const titleProblem = titleMayStayEmpty ? null : saver.problems.title
  const titleCount = characterCount(saver.shown.title)
  const descriptionTotal = descriptionCount(
    saver.shown.description,
    post.credits_line
  )

  return (
    <div className="flex flex-col gap-5">
      <div className="flex flex-col gap-1.5">
        <div className="flex items-baseline gap-1.5">
          <label
            htmlFor={`${ids}-title`}
            className="text-sm font-medium text-ink"
          >
            Title
          </label>
          <span id={`${ids}-title-note`} className="text-xs text-ink-soft">
            Only YouTube shows it
          </span>
        </div>
        <Input
          id={`${ids}-title`}
          value={saver.shown.title}
          disabled={locked}
          aria-invalid={titleProblem !== null}
          aria-describedby={`${ids}-title-note ${ids}-title-count ${ids}-title-problem`}
          onChange={(event) => saver.change("title", event.target.value)}
          onBlur={saver.saveAfterLeavingField}
        />
        <Count
          id={`${ids}-title-count`}
          used={titleCount}
          limit={TITLE_LIMIT}
        />
        <Problem id={`${ids}-title-problem`} sentence={titleProblem} />
      </div>

      <div className="flex flex-col gap-1.5">
        <label
          htmlFor={`${ids}-description`}
          className="text-sm font-medium text-ink"
        >
          Description
        </label>
        <Textarea
          id={`${ids}-description`}
          rows={8}
          value={saver.shown.description}
          disabled={locked}
          aria-invalid={saver.problems.description !== null}
          aria-describedby={`${ids}-description-count ${ids}-description-problem`}
          onChange={(event) => saver.change("description", event.target.value)}
          onBlur={saver.saveAfterLeavingField}
        />
        {post.credits_line !== null && post.credits_line !== "" && (
          <div className="flex flex-col gap-1 rounded-lg border border-hairline bg-surface px-2.5 py-2">
            <span className="text-xs font-medium text-ink-soft">
              Credits line, added under the description
            </span>
            <p className="text-sm break-words whitespace-pre-wrap text-ink">
              {post.credits_line}
            </p>
          </div>
        )}
        <Count
          id={`${ids}-description-count`}
          used={descriptionTotal}
          limit={descriptionLimit}
          note={
            post.credits_line !== null && post.credits_line !== ""
              ? "includes the credits line"
              : null
          }
        />
        <Problem
          id={`${ids}-description-problem`}
          sentence={saver.problems.description}
        />
      </div>

      <fieldset className="flex flex-col gap-2" disabled={privacyLocked}>
        <legend className="mb-1 text-sm font-medium text-ink">
          Who can see it on YouTube
        </legend>
        <div className="flex flex-wrap gap-x-5 gap-y-2">
          {PRIVACY_CHOICES.map((choice) => (
            <label
              key={choice.value}
              className="flex items-center gap-2 text-sm text-ink"
            >
              <input
                type="radio"
                name={`${ids}-privacy`}
                value={choice.value}
                checked={saver.shown.privacy === choice.value}
                disabled={privacyLocked}
                onChange={() => {
                  onPrivacyChosen(choice.value)
                  saver.change("privacy", choice.value)
                  void saver.flush()
                }}
                className="size-4 accent-brand-ink"
              />
              {choice.label}
            </label>
          ))}
        </div>
      </fieldset>
    </div>
  )
}

function Count({
  id,
  used,
  limit,
  note = null,
}: {
  id: string
  used: number
  limit: number
  note?: string | null
}) {
  return (
    <p
      id={id}
      className={cn(
        "text-xs",
        used > limit ? "font-medium text-failed-ink" : "text-ink-soft"
      )}
    >
      {`${used.toLocaleString("en-US")} / ${limit.toLocaleString("en-US")}`}
      {note !== null && <span className="ml-1.5">({note})</span>}
    </p>
  )
}

/** Why what is typed can't be saved, said next to its field. */
function Problem({ id, sentence }: { id: string; sentence: string | null }) {
  if (sentence === null) return null
  return (
    <p id={id} role="alert" className="text-xs text-failed-ink">
      {sentence}
    </p>
  )
}
