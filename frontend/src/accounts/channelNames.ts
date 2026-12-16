/** "subspace (@example_channel)", or only the title when there is no handle. */
export function channelWithHandle(
  title: string | null,
  handle: string | null
): string {
  if (title === null) return handle ?? "this channel"
  return handle === null ? title : `${title} (${handle})`
}

/** How a channel is named in a sentence: its handle, else its title. */
export function channelShortName(
  title: string | null,
  handle: string | null
): string {
  return handle ?? title ?? "the saved channel"
}
