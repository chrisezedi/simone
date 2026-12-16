/** "YouTube ✓" with the link to the posted video, in a new tab. */
export function YouTubeLink({ address }: { address: string }) {
  return (
    <a
      href={address}
      target="_blank"
      rel="noreferrer"
      className="inline-flex items-center gap-1 text-sm font-medium text-ready-ink underline underline-offset-2"
    >
      YouTube <span aria-hidden="true">✓</span>
      <span className="sr-only">(opens the video in a new tab)</span>
    </a>
  )
}
