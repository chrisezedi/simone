import { client } from "./generated/client.gen"
import { postShowInFolderBriefsBriefIdVideoShowInFolderPost } from "./generated"
import { isErrorOut } from "./addTopic"
import { REQUEST_TIMEOUT_MS, withTimeout } from "./timeout"

/** What the panel says when Show in folder got no answer it explains. */
export const SHOW_IN_FOLDER_UNREACHABLE = "Couldn't reach Simone, try again"

/** The made video's address for the panel's player (`GET /briefs/{id}/video/file`). */
export function videoFileUrl(briefId: string): string {
  const base = client.getConfig().baseUrl ?? ""
  return `${base}/briefs/${encodeURIComponent(briefId)}/video/file`
}

/** The picture that stands for the video on its card (`GET /briefs/{id}/video/cover`). */
export function videoCoverUrl(briefId: string): string {
  const base = client.getConfig().baseUrl ?? ""
  return `${base}/briefs/${encodeURIComponent(briefId)}/video/cover`
}

/** The address that saves the made video as a file (`?download=true`). */
export function videoDownloadUrl(briefId: string): string {
  return `${videoFileUrl(briefId)}?download=true`
}

/**
 * `POST /briefs/{id}/video/show-in-folder`: opens Finder with the video selected. Resolves on
 * 204; otherwise rejects with an `Error` whose message is the line to show under the button (the
 * API's own reason when it gave one).
 */
export async function postShowInFolder(
  briefId: string,
  timeoutMs: number = REQUEST_TIMEOUT_MS
): Promise<void> {
  const result = await postShowInFolderBriefsBriefIdVideoShowInFolderPost({
    path: { brief_id: briefId },
    signal: withTimeout(new AbortController().signal, timeoutMs),
  })
  if (result.response?.ok === true) return
  throw new Error(
    isErrorOut(result.error) ? result.error.error : SHOW_IN_FOLDER_UNREACHABLE,
    { cause: result.error }
  )
}
