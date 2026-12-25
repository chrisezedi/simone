import type { InstagramAccountOut } from "@/api/generated"

/** What the row says in each state: who is connected, or what is wrong and what to do. */
function statusSentence({ state, username }: InstagramAccountOut): string {
  switch (state) {
    case "connected":
      return username === null ? "Connected" : `Connected as @${username}`
    case "token_missing":
      return "Not connected. Add INSTAGRAM_ACCESS_TOKEN to .env, then restart Simone."
    case "test_database_needs_pretend":
      return "This server uses the test database (simone_test), so it won't talk to the real Instagram. Set SIMONE_PRETEND_INSTAGRAM_URL to the pretend Instagram."
    case "token_refused":
      return "Instagram refused the access token. Put a new INSTAGRAM_ACCESS_TOKEN in .env, then restart Simone."
    case "no_account":
      return "The access token doesn't give Simone any Instagram account. Put a token made for your account in INSTAGRAM_ACCESS_TOKEN in .env, then restart Simone."
    case "unreachable":
      return "Couldn't reach Instagram, so Simone can't tell whether it is connected. Check your internet, then open this page again."
  }
}

/** What the Instagram row holds. No button: Instagram is connected with a setting in `.env`. */
export function InstagramAccountDetails({
  instagram,
}: {
  instagram: InstagramAccountOut
}) {
  return <p className="text-sm text-ink">{statusSentence(instagram)}</p>
}
