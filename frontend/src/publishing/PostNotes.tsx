import type { PostOut } from "@/api/generated"

/** The AI-content fact and, when there are any, the numbers the owner should check. */
export function PostNotes({ post }: { post: PostOut }) {
  return (
    <div className="flex flex-col gap-2 text-sm text-ink">
      <p>
        {post.has_ai_content
          ? "AI content: on. This video has AI-made pictures or clips, so YouTube and Instagram are told."
          : "AI content: off. This video has no AI-made pictures or clips."}
      </p>
      {post.numbers_to_check.length > 0 && (
        <p className="rounded-lg border border-hairline bg-surface px-2.5 py-2">
          {`Check these numbers against the script: ${post.numbers_to_check.join(", ")}. Simone couldn't find them in the script or the checked facts.`}
        </p>
      )}
    </div>
  )
}
