# Backlog

Work pushed to later. The most important task is at the top, and the owner controls the order. Nothing here is started until the owner asks.

**"Do the next backlog task"** means: take the top task that isn't waiting for anything, and only that one. Check it is still true in the code, follow `~/.claude/WORKFLOW.md`, show the owner the result, and move it to Done once they approve.

## To do

### The draft review runs again in research
- **What happens now:** the step that reviews a draft brief fails on every run, and research carries on without it. Seen on 2026-12-16 as a 404, "No endpoints found for google/gemini-4-argon". The step is set to use only the provider `google-ai-studio`, and that day OpenRouter offered the model only through `google-vertex/global`.
- **Why it can wait:** the fact checks still run, but every new brief misses a review that was meant to happen.
- **Where to look:** the `reflect` step in `src/core/config.py`; how the provider is sent in `src/core/llm/client.py`. The check at https://openrouter.ai/api/v1/models/google/gemini-4-argon/endpoints is free.
- **Done when:** a new brief's Langfuse trace shows the `reflect` step finishing without an error. It adds a small cost per video; tell the owner how much.

### The card shows the full cost of a video
- **What happens now:** the card counts only the video and the post text. The first posted video showed $0.39 but cost $0.88: research ($0.446) and the script ($0.039) were missing.
- **Why it can wait:** nothing breaks, but the number shown is less than half the real one.
- **Where to look:** `_cost_so_far` in `src/core/api/card.py`. The script's cost is in `scripts.cost_usd`. Research's cost is only sent to Langfuse (the end of `src/agents/research/pipeline/run.py`), so it first needs saving on the brief.
- **Done when:** a new video's card and panel show research, script, video and post text added together. Briefs made earlier say their research cost isn't known.

### The photo licence check refuses licence names it shouldn't accept
- **What happens now:** "CC BY 1.0", "CC BY" with no version, and country versions such as "CC BY 3.0 DE" pass the check, although only CC BY 2.0, 2.5, 3.0 and 4.0 were meant to.
- **Why it can wait:** photo searches already ask only for allowed licence categories, so one slipping through should be rare.
- **Where to look:** `CC_BY_LICENCE` and `_is_allowed_licence` in `src/agents/video/wikimedia_client.py`.
- **Done when:** the owner has decided whether country versions are allowed, and tests show which names pass and which don't.

### I can choose the video's cover
- **What happens now:** YouTube picks the cover.
- **Why it can wait:** videos post fine without one.
- **Waiting for:** the owner to turn on Intermediate features for @example_channel in YouTube Studio (Settings, Channel, Feature eligibility). Until then YouTube refuses covers.
- **Where to look:** `src/agents/publisher/youtube_upload.py`, `frontend/src/publishing/ReviewPanel.tsx`. The login already allows setting covers.
- **Done when:** the owner picks a picture from the video before posting, and YouTube shows it as the cover.

### I can see how much of the upload is done
- **What happens now:** the card only says "Posting to YouTube…".
- **Why it can wait:** it is only for comfort.
- **Where to look:** `_send_file` in `src/agents/publisher/youtube_upload.py`, `frontend/src/publishing/PostToChannelButton.tsx`, `frontend/src/board/BoardCard.tsx`.
- **Done when:** the card and the panel show a percentage that goes up while a video uploads.

### An upload continues after a lost connection
- **What happens now:** the card says to check the channel, and the owner posts again from the start.
- **Why it can wait:** it should be rare, and nothing is lost.
- **Where to look:** `src/agents/publisher/youtube_upload.py`, `src/agents/publisher/post_to_youtube_job.py`. YouTube gives an upload address that can be asked how much arrived. Never save or log it as plain information: it works like a key.
- **Done when:** after the connection is cut halfway, pressing Post again continues the same upload and makes only one video.

### The card follows changes made on YouTube
- **What happens now:** the card keeps saying "YouTube ✓" after a video is deleted on YouTube, and the panel keeps the old privacy setting.
- **Why it can wait:** the owner made the change, so they know about it.
- **Where to look:** `src/core/api/card.py`, `src/core/db/posts_repo.py`. The login already allows looking a video up; a deleted one comes back as an empty list.
- **Done when:** after changing the privacy or deleting a video on YouTube, the board shows it.

### I can post a video again after deleting it from YouTube
- **What happens now:** a posted video has no Post button any more, so the owner uploads the file by hand.
- **Why it can wait:** it should be rare, and the file is in the video's folder.
- **Waiting for:** "The card follows changes made on YouTube", so Simone knows the video is gone.
- **Where to look:** `start_posting` in `src/core/db/posts_repo.py`, `src/core/api/post_routes.py`.
- **Done when:** a video deleted on YouTube can be posted again from the board with its text kept, and one that is still there can't.

### Simone posts to Instagram and Facebook
- **What happens now:** Simone posts only to YouTube.
- **Waiting for:** the owner's Meta account issue to be fixed. Two choices are still open: how photo credits are shown, and how the account is connected.
- **Where to look:** `src/agents/publisher/`, `src/core/api/connected_accounts_routes.py`.
- **Done when:** the owner posts a finished video to Instagram from the board. Facebook comes after.

### Simone sends videos to TikTok
- **What happens now:** Simone posts only to YouTube.
- **Waiting for:** a website, which TikTok asks for. Probably drafts only, finished by the owner in the TikTok app.
- **Where to look:** `src/agents/publisher/`.
- **Done when:** a finished video arrives as a draft in the owner's TikTok app.

## Done

- 2026-12-16: **Happy path first in the workflow.** Edge cases are marked now or later, the owner decides, and "later" goes in this file.
- 2026-12-16: **Simone posts to YouTube.** Connect the channel, review the post and upload it from the board. The first real video was posted as private.
