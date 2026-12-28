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

### I can make a finished video again
- **What happens now:** a brief has one video, and the board and `make_video` can only retry a failed one, so a finished video can't get newer pictures or fixes.
- **Why it can wait:** the next videos get every fix.
- **Where to look:** `src/core/db/videos_repo.py` (one video per brief), `frontend/src/board/VideoButton.tsx`.
- **Done when:** the owner can make a finished, unposted video again from the board, and sees what it may cost first.

### Every picture scene has a backup photo search
- **What happens now:** when code has to repair a video's plan, the photo scenes it makes have no backup search, so one that finds no photo keeps the photo before it.
- **Why it can wait:** repaired plans are rare, and the scene is never blank.
- **Where to look:** `_with_text_cards_capped` and `_with_words_from_lines` in `src/agents/video/cards/card_plan.py`.
- **Done when:** a photo scene made by a repair also tries a backup search.

### A backup photo that didn't fit isn't checked twice

- **What happens now:** when Wikimedia keeps refusing a scene's backup search, the scene is tried again later, and a backup photo Opus already turned down is checked and paid for again (about $0.02 each time, three times at most).
- **Why it can wait:** it needs the scene's own photos and its backup to fail while Wikimedia is also refusing searches, and it costs a few cents.
- **Done when:** a backup search that found nothing is remembered for the rest of the run.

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

### Simone posts to Facebook
- **What happens now:** the Post button sends to YouTube and Instagram.
- **Why it can wait:** the owner wants Instagram working first. The access token already has a Meta app behind it.
- **Where to look:** copy how Instagram is done: `src/agents/publisher/instagram_*.py`, `post_to_instagram_job.py`, `src/core/api/send_post.py`, `src/core/db/post_deliveries_repo.py`.
- **Done when:** Facebook is a third tick under Where to post, and a finished video arrives there.

### Stopping Simone while Instagram downloads the video
- **What happens now:** Ctrl+C also stops `cloudflared`, so Instagram can't finish the download, Simone waits for it to give up and nothing is posted. After a crash, `cloudflared` can keep running with nothing behind it.
- **Why it can wait:** it has to happen in the middle of a post, and nothing is posted twice.
- **Where to look:** `_run_cloudflared` in `src/agents/publisher/temporary_video_link.py`.
- **Done when:** stopping Simone lets the download finish, and no `cloudflared` is left behind.

### I can connect Instagram with a button
- **What happens now:** the owner makes an access token on Meta's site and puts it in `.env` as `INSTAGRAM_ACCESS_TOKEN`.
- **Why it can wait:** the token never runs out, so it is done once.
- **Where to look:** `src/agents/publisher/instagram_connection.py`, `frontend/src/accounts/`.
- **Done when:** Connect on the Connected accounts page is enough, as for YouTube.

### Simone notices when I delete a reel
- **What happens now:** a reel deleted on Instagram still shows as posted, and can't be posted again.
- **Why it can wait:** rare. The same is true for YouTube (see the two YouTube tasks above).
- **Where to look:** `src/core/db/post_deliveries_repo.py`.
- **Done when:** the card says the reel is gone and offers to post it again.

### I can try a reel on people who don't follow me first
- **What happens now:** every reel goes to everyone at once. Instagram also has trial reels, shown to non-followers first.
- **Why it can wait:** the account is new, with few followers to protect.
- **Where to look:** `prepare_reel` in `src/agents/publisher/instagram_upload.py`; check Meta's docs for `trial_params`.
- **Done when:** the review has a trial choice for Instagram and the reel shows as a trial in the app.

### Stopping Simone doesn't wait for an Instagram post
- **What happens now:** Ctrl+C while Instagram is processing a video can take several minutes, because Simone waits for the post to end. Killing it is safe: the next start says what happened and nothing is posted twice.
- **Why it can wait:** annoying, but nothing is lost.
- **Where to look:** `_stop_video_lane_then_pool` in `src/core/api/app.py`; the waits in `src/agents/publisher/post_to_instagram_job.py`.
- **Done when:** Simone stops within a few seconds during an Instagram post, and the card says what happened.

### Posting doesn't wait behind research
- **What happens now:** posting and research share two workers, so with two researches running a post says "Posting to..." while it waits, and an Instagram post holds a research place for minutes.
- **Why it can wait:** it is only slower.
- **Where to look:** `submit_posting_job` in `src/core/api/app.py`.
- **Done when:** a post starts at once while two researches run.

### An Instagram upload that can't be found is treated with care
- **What happens now:** after a lost publish answer, "no such upload" from Instagram counts as not posted. Meta may give the same answer (code 100, subcode 33) to a token that isn't allowed to see it, so a new token from another app could lead to a second reel.
- **Why it can wait:** it takes a lost answer and a new token between two presses.
- **Where to look:** `ask_if_published` in `src/agents/publisher/instagram_upload.py`.
- **Done when:** Simone tells the two apart, or asks the owner to check.

### The card is clear when Simone isn't sure a video was posted
- **What happens now:** after a lost answer the card says "Not posted to Instagram" and also "may already be posted". A reel found later links to the profile, though the link says it opens the video. For YouTube there is no way to say "it is there", so the warning stays.
- **Why it can wait:** rare, and nothing is posted twice.
- **Where to look:** `frontend/src/publishing/DeliveryLine.tsx`, `src/core/api/card.py`.
- **Done when:** the card says "Not sure it's on X", and the owner can answer "it is there" for YouTube.

### The board works better with only a keyboard
- **What happens now:** after pressing Post with Enter, the focus leaves the panel. Opening a card with Enter puts the focus on Move to Issues, so a second Enter could move the card.
- **Why it can wait:** the owner uses a mouse.
- **Where to look:** `frontend/src/publishing/PostToAccountsButton.tsx`, `frontend/src/board/BriefDetail.tsx`.
- **Done when:** the focus stays in the panel after Post, and a card opens with the focus on its heading.

### Simone sends videos to TikTok
- **What happens now:** Simone posts to YouTube and Instagram.
- **Waiting for:** a website, which TikTok asks for. Probably drafts only, finished by the owner in the TikTok app.
- **Where to look:** `src/agents/publisher/`.
- **Done when:** a finished video arrives as a draft in the owner's TikTok app.

### A false fact found on another page is left out too
- **What happens now:** when a main answer fails because one fact is false, only that fact is left out of the second try. If another page says the same thing, that copy is still offered, and the second try can fail on it.
- **Why it can wait:** nothing false gets through, because the copy is checked too. It only wastes a try or about $0.03.
- **Where to look:** `_facts_not_kept` and `removed_fact_ids` in `src/agents/research/pipeline/settle_main_answer.py`.
- **Done when:** a fact that repeats one already found false isn't offered to the second try or the writer.

### The panel shows what the first try at a main answer got wrong
- **What happens now:** when the second try passes, the fact found false in the first try is only in Langfuse, not among the removed facts.
- **Why it can wait:** the finished brief is correct; only the history is missing.
- **Where to look:** `src/agents/research/pipeline/verdict_rows.py` and `_end_with_failed_main_answer` in `src/agents/research/pipeline/run.py`.
- **Done when:** facts found false in either try show under removed facts.

### The script says when a fact is unsure
- **What happens now:** a fact the judges couldn't confirm stays in the brief, marked as unsure in the panel, but the scriptwriter isn't told. On 2026-12-16 a script said El Castillo "was designed to welcome a god", which the judge called a popular tourist claim.
- **Why it can wait:** the owner reads the script, and the panel marks the fact. Older scripts could already do this.
- **Where to look:** `src/agents/scriptwriter/brief_to_model_input.py`; the verdicts in `src/core/db/briefs_repo.py`; `prompts/scriptwriter/write_script.md`.
- **Done when:** an unsure fact is left out of the script or said with its doubt ("some say"), and an older brief's script input doesn't change.

### The panel shows which main answer failed, and why
- **What happens now:** when both tries at a main answer fail, the card says it didn't hold up and repeats the question. If the sentence failed but its facts passed, the panel doesn't show the sentence or the reason.
- **Why it can wait:** Retry works, and a second try now makes this ending rarer.
- **Where to look:** `frontend/src/board/BriefDetail.tsx` (`FailedFactsDetail`); `fact_check_counts` in `src/core/api/models.py`. The sentence and the reason are saved in the verdict rows with claim id `answer`.
- **Done when:** the panel of such a card shows the refused sentence and the judge's reason.

### One unusable reply when choosing the main answer doesn't end the run
- **What happens now:** if the model cites a fact it wasn't given, or writes a badly formed question, the run ends with an error after the first research is paid for.
- **Why it can wait:** it hasn't happened in any real run so far, and Retry works. It costs about $0.10 to $0.20 each time.
- **Where to look:** `src/agents/research/pipeline/choose_main_answer.py`; the one retry for badly formed replies in `src/core/llm/client.py`.
- **Done when:** such a reply is asked for once more before the run ends.

### A run that stops early keeps the checks it paid for
- **What happens now:** if research fails after the main answer passed its check, its verdicts are only in Langfuse, and Retry pays for them again.
- **Why it can wait:** it costs a few cents, and it should be rare.
- **Where to look:** `src/agents/research/pipeline/run.py`, `src/agents/research/pipeline/verdict_rows.py`.
- **Done when:** the verdicts are saved on every ending that comes after the check.

### Test sets keep a brief's checked main answer
- **What happens now:** `src/agents/scriptwriter/dataset_v2.py` rebuilds briefs without the "checked" mark, so a test set made from new briefs runs the scriptwriter without its main answer.
- **Why it can wait:** no test set has been made from new briefs yet.
- **Where to look:** where `dataset_v2.py` builds a `GatedBrief`.
- **Done when:** a test-set brief made from a new brief keeps its main answer.

### Scripts get a score for how well they stay on the main answer
- **What happens now:** only the owner's reading catches a script that drifts from its main answer.
- **Why it can wait:** the owner's own reading comes first, and a judge needs real weak scripts to be tested on.
- **Waiting for:** the main answer research feature, and several scripts the owner has read and graded.
- **Where to look:** the existing judges in `src/agents/scriptwriter/script_judges.py` and `prompts/scriptwriter-judges/`.
- **Done when:** a judge agrees with the owner's grades on scripts that stay on the answer and scripts that drift.

### Photos are searched while the diagrams are being drawn
- **What happens now:** Simone draws the diagrams (about 3 minutes each, one after another so they match) before she starts looking for the photos.
- **Why it can wait:** it only costs time, and the diagrams have to be tested first.
- **Where to look:** `find_card_pictures` in `src/agents/video/cards/card_pictures.py`.
- **Done when:** the photo searches run during that wait.

### Retry draws a diagram that failed for a passing reason
- **What happens now:** when Opus doesn't answer in time, the card gets a photo and a note says its diagram is missing. That photo is saved, so Retry keeps it.
- **Why it can wait:** it only happens when Opus is slow or down, and the note tells the owner.
- **Where to look:** `saved_picture` in `src/agents/video/cards/card_pictures.py`.
- **Done when:** Retry draws such a diagram again.

### Diagram labels go through the on-screen fact check
- **What happens now:** a diagram's labels (up to five) aren't checked against the script and brief.
- **Why it can wait:** the diagram is drawn from the checked script, and the owner watches each video.
- **Where to look:** `_words_shown_on_cards` in `src/agents/video/cards/make_card_video_job.py`.
- **Done when:** a label that isn't in the script or brief leaves a note.

### A diagram's code runs in a locked room
- **What happens now:** a diagram's motion is checked against a list of words it may not use (network, page, clocks). Code written to dodge the list could still reach the page while Simone renders it.
- **Why it can wait:** the code comes from Opus, which sees only Simone's own checked script, and it runs only in the hidden browser that makes the video.
- **Where to look:** `find_unsafe_parts` in `src/agents/video/cards/diagram_page.py`.
- **Done when:** a diagram's motion can only use the drawing helpers, whatever it says.

### More "how" questions get the How it works story
- **What happens now:** only questions that say "work" or "works" get it. "How does a fridge keep food cold?" is told as a why story.
- **Why it can wait:** the owner types topics as "How X works".
- **Where to look:** `HOW_IT_WORKS_QUESTION` in `src/agents/scriptwriter/script_prompt.py`.
- **Done when:** a question about a process gets the How it works story however it is worded, and questions about numbers, history or reasons still get the Why story.

### A real video clip that doesn't show the card's subject is turned down
- **What happens now:** a clip can be used although it doesn't show what the card is about. On 2026-12-21 a "Tailrace" card showed a ruined castle and a football pitch, and a "melting snow" card showed a forest with no snow.
- **Why it can wait:** the owner watches each video before posting it.
- **Where to look:** the check on real clips in `src/agents/video/cards/`, and why it passed these two.
- **Done when:** both of those clips are turned down for those cards, and a clip that does show its subject is still used.

### I can move a card out of Issues
- **What happens now:** a card moved to Issues stays there for good, even once its problem is resolved.
- **Why it can wait:** the owner asked to keep resolved cards in Issues for now (2026-12-23).
- **Where to look:** `move_brief_to_issues` in `src/core/db/briefs_repo.py`; the column rule in `src/core/api/card.py`.
- **Done when:** a card in Issues has a button that sends it back to the column it would otherwise be in.

### A card can hold more than one note
- **What happens now:** each card has one note box with one Addressed tick.
- **Why it can wait:** the owner asked for one box per card for now (2026-12-23).
- **Where to look:** `owner_note` on `briefs`; `save_owner_note` in `src/core/db/briefs_repo.py`; the note box in `frontend/src/board/`.
- **Done when:** the owner can add several notes to a card, each with its own Addressed tick and date.

### Simone acts on the owner's notes
- **What happens now:** notes are only read by Claude when the owner asks; Simone never sees them.
- **Why it can wait:** the owner wants to discuss each note with Claude first (2026-12-23).
- **Where to look:** the script job (`src/core/board_script_job.py`) and where a script is written again.
- **Done when:** the owner has decided which notes Simone should act on, and how.

### Moving a card to Issues while Simone works on it
- **What happens now:** the card moves to Issues, and the research, script or video keeps running there.
- **Why it can wait:** nothing is lost; the job finishes as usual.
- **Where to look:** the move-to-issues route in `src/core/api/app.py`.
- **Done when:** the owner has decided whether the button should be hidden, or the job stopped, while Simone is working.

### A deployed Simone keeps its videos in cloud storage
- **What happens now:** finished videos are kept in a folder on the Mac that runs Simone (`LocalFolderVideoStore` in `src/core/finished_video_store.py`).
- **Why it can wait:** Simone isn't deployed. On a hosted server the disk can be wiped, so videos would need object storage (S3, R2 or similar).
- **Where to look:** add a second `FinishedVideoStore` that saves to the bucket; the board would play through short-lived signed links. The card and panel ask `video_file_state_on_this_computer`, which a cloud store would answer from its own records.
- **Done when:** a video made on the deployed Simone plays on the board and survives a server restart.

### The old working folders take less space
- **What happens now:** videos made before 24 December still have their render and mixed audio in their working folders (about 5.4 GB in all). New videos drop them once saved.
- **Why it can wait:** it only uses disk space. Deleting them needs the owner's yes.
- **Where to look:** `remove_what_a_saved_video_no_longer_needs` in `src/agents/video/video_working_folder.py`, run for each ready video already in the video library.
- **Done when:** each ready video's working folder has no `render/` or `mixed-audio.wav`, and every video still plays.

### Old copies in Downloads are tidied
- **What happens now:** videos saved before 24 December are also in `~/Downloads/Simone Videos`. The board no longer uses them.
- **Why it can wait:** they are the owner's files; whether to keep them is the owner's call.
- **Done when:** the owner has decided, and acted on it themselves.

### A Download that fails stays on the board
- **What happens now:** if a video's file is moved or blocked after its panel opened, clicking Download opens the API's error (raw JSON) in the tab, because the board and API are on different addresses.
- **Why it can wait:** rare (the panel already hides Download when the file can't be opened); Back returns to the board.
- **Where to look:** `frontend/src/board/VideoSection.tsx`; check the file first, or fetch it and save it from the board.
- **Done when:** a failed Download shows the plain message under the button and the board stays open.

### Publish says up front when the video can't be opened
- **What happens now:** on a video Simone isn't allowed to open, Publish still asks for the Google sign-in and writes a paid post draft (about $0.02) before the review says it can't post.
- **Why it can wait:** rare since the video library; small cost; posting itself is refused.
- **Where to look:** the publish flow's first step in `frontend/src/publishing/` and the draft route in `src/core/api/post_routes.py`.
- **Done when:** Publish on such a video says why at once, with no sign-in and no draft.

### A card's picture is right when a video opens with a diagram
- **What happens now:** the board's picture is cut from where the first photo sits, so a video that opens with a diagram shows only part of it. None of the 9 finished videos do (checked 2026-12-25).
- **Why it can wait:** the picture is only for recognising the card.
- **Where to look:** `src/agents/video/cards/cover_picture.py`.
- **Done when:** a video that opens with a diagram has a whole, clear picture on its card.

### Cards in a wide Issues column keep the keyboard's place
- **What happens now:** with two cards side by side, the Tab key goes down the left side and then the right, and a new card moves the others across, which loses the keyboard's place and any message on a card.
- **Why it can wait:** it only affects using the board by keyboard, or a card arriving at that moment.
- **Where to look:** `SideBySide` in `frontend/src/board/Board.tsx`.
- **Done when:** Tab follows newest to oldest, and a new card leaves the others' messages in place.

### A refused key message names the right key, and a passing refusal is tried again
- **What happens now:** on 2026-12-28 a script failed after 1.5 seconds with "OpenRouter refused the key" (401, "Provider returned error"), though the same key had just worked for research. Pressing Retry worked. Scripts go through OpenRouter on the owner's own Anthropic key, so the refusal probably came from Anthropic, not OpenRouter.
- **Why it can wait:** it was seen once, nothing was lost, and Retry fixed it. But the message could make someone replace a key that works.
- **Where to look:** `failure_for_status` in `src/core/llm/client.py` (401 is never tried again), `src/core/model_error_reasons.py`. OpenRouter's error body may name the provider: check a real one first.
- **Done when:** a refusal from the model's provider says so, and one that passes is tried again before the card shows a failure.

### A long video with diagrams has enough time in Docker
- **What happens now:** each try at a video stops after one hour. Drawing is about six times slower in Docker (a 96-second video took 6.5 minutes on the owner's Mac, 2026-12-28), and diagram cards are drawn separately with the same tool. On a slow computer a try could end with "Took too long".
- **Why it can wait:** it hasn't happened, and Retry keeps the finished work and gets a new hour.
- **Where to look:** `VIDEO_ATTEMPT_TIME_LIMIT_SECONDS` in `src/core/config.py`, `SIMONE_RENDER_TIME_LIMIT_SECONDS` in `docker-compose.yml`.
- **Done when:** a video with three diagrams finishes in Docker on a slow computer in one try.

### The server warns at startup about every prompt that differs
- **What happens now:** with Langfuse on, the startup warning covers the script and post prompts only. A research or video prompt that differs is noticed when a job needs it.
- **Why it can wait:** that job stops before spending anything and says what to do.
- **Where to look:** `_build_startup_prompt_check` in `src/core/api/app.py`.
- **Done when:** the warning names any differing prompt of any agent.

### The board doesn't say "prompt v0"
- **What happens now:** with local prompts on, a script says "Written with prompt v0" and a brief "judge-true v0", because a local file has no version number.
- **Why it can wait:** it is only the wording.
- **Where to look:** `frontend/src/board/BriefDetail.tsx`.
- **Done when:** it says "Written with the local prompt files" instead.

### I can post to Instagram from Docker
- **What happens now:** posting needs `cloudflared`, which isn't in the Docker image, so it only works without Docker. `.env.example` says so.
- **Why it can wait:** the owner posts without Docker.
- **Where to look:** `Dockerfile`, `src/agents/publisher/post_to_instagram_job.py`.
- **Done when:** a post to the pretend Instagram works from the Docker server.

### HyperFrames' own packages are locked
- **What happens now:** HyperFrames is pinned to one version, but the packages it brings along aren't. A hijacked one could run on the computer of someone who runs Simone without Docker.
- **Why it can wait:** very unlikely, and since 2026-12-28 those programs are never given Simone's keys. In Docker it stays inside the container.
- **Where to look:** `hyperframes_command` in `src/agents/video/hyperframes_render.py`, the `npx` line in `Dockerfile`.
- **Done when:** HyperFrames is installed from a lockfile with `npm ci`.

### Picture downloads only come from the expected websites
- **What happens now:** Commons and Pexels downloads follow a redirect to any address, and the size is checked after the whole file is read.
- **Why it can wait:** the addresses come from those two services' own answers.
- **Where to look:** `src/agents/video/wikimedia_client.py`, the Pexels client.
- **Done when:** another website is refused, and reading stops at the size limit.

### Printing the settings never shows a key
- **What happens now:** nothing prints the whole settings object, but if something did, it would show the OpenRouter, Exa, Langfuse and Pexels keys.
- **Why it can wait:** no code does it.
- **Where to look:** `Settings` in `src/core/config.py`; the YouTube and Instagram secrets already use `repr=False`.
- **Done when:** a test prints the settings and finds no key.

### The Claude Code check is kind to people without uv
- **What happens now:** `.claude/settings.json` runs lint and type checks when Claude finishes. For someone who only has Docker, `uv` is missing, so the check fails and tells Claude to keep working.
- **Why it can wait:** it harms nothing, and only affects people who open Simone in Claude Code without `uv`.
- **Where to look:** `.claude/hooks/fast_checks_before_finishing.sh`.
- **Done when:** the check is skipped, with one line saying why, when `uv` isn't installed.

## Done

- 2026-12-16: **Happy path first in the workflow.** Edge cases are marked now or later, the owner decides, and "later" goes in this file.
- 2026-12-16: **Simone posts to YouTube.** Connect the channel, review the post and upload it from the board. The first real video was posted as private.
- 2026-12-24: **Research around one main answer.** Research finds one main answer to the question, checks it, then researches again to make the brief rich; How X works videos draw animated diagrams.
- 2026-12-24: **Published, Issues and notes on the board.** Posted videos move to Published; the owner can move any card to Issues (from the card or its panel), and failed research goes there by itself; each card has one note that can be marked addressed.
- 2026-12-24: **Finished videos live in Simone's own video library.** The board plays from it, has Download, and says plainly when a file can't be opened; the 8 earlier videos were moved there.
- 2026-12-25: **One Post button for YouTube and Instagram.** A finished video goes to every ticked account; Instagram gets the full HD video through a temporary link.
- 2026-12-25: **Instagram gets full HD or nothing.** The small, soft copies are gone; a big video gets a lighter full HD copy, and when it doesn't get through the card says why.
- 2026-12-25: **A tidier board with pictures.** Finished videos show a picture on their card, empty stages fold to strips, cards say less, and time per stage is in the panel.
