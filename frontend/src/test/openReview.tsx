import { screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"

import { BoardPage } from "@/board/BoardPage"
import type { PostOut } from "@/api/generated"
import type { Page } from "@/navigation"
import { renderWithQuery } from "@/test/renderBoard"

import {
  REVIEW_NAME,
  serveFinishedVideoBoard,
  servePost,
  VIDEO_TOPIC,
} from "./servePost"

/**
 * Serves a finished video with `post` already made, opens its panel and presses Publish, so the
 * review panel is open.
 */
export async function openReviewOf(
  post: PostOut,
  {
    sendTabTo = () => undefined,
    onNavigate,
    withOtherVideo = false,
  }: {
    sendTabTo?: (address: string) => void
    onNavigate?: (page: Page) => void
    withOtherVideo?: boolean
  } = {}
) {
  serveFinishedVideoBoard({}, { withOtherVideo })
  const api = servePost(post)
  const user = userEvent.setup()
  const rendered = renderWithQuery(
    <BoardPage sendTabTo={sendTabTo} onNavigate={onNavigate} />
  )
  await user.click(
    await screen.findByRole("button", { name: new RegExp(VIDEO_TOPIC) })
  )
  const topic = await screen.findByRole("dialog", { name: VIDEO_TOPIC })
  await user.click(
    await within(topic).findByRole("button", { name: "Publish" })
  )
  const review = await screen.findByRole("dialog", { name: REVIEW_NAME })
  await within(review).findByRole("textbox", { name: "Title" })
  return { api, user, review, ...rendered }
}
