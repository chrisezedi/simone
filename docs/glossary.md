# Glossary

Domain terms used in this project. Updated as new concepts are introduced.

| Term | Definition |
|------|-----------|
| Brief (research brief) | The structured output Simone produces for one topic: summary, angle, claims, key points, caveats and sources. |
| Claim | One atomic fact, carrying one verbatim quote per cited source and the IDs of those sources. |
| Key point | One ordered beat of the video outline, built only from claims it cites. |
| Quote | At least 8 words copied verbatim from a source's retrieved text that back a claim. It is verified by code at extraction and again on the final brief. |
| Corroborated | A claim backed by sources from 2 or more independent origins (distinct registrable domains, with copies of the same work counted once). |
| Single source | A claim backed by only one independent source. |
| Disputed | A claim where sources disagree or the source itself hedges. It must be attributed to a specific named source. |
| Attribution | Naming the specific source that makes a disputed claim, e.g. "According to the WHO…". |
| Hook potential | A flag on a corroborated, undisputed, surprising claim suitable for opening a video. The scriptwriter writes the hook. |
| Topic type | Simone's classification of a topic as `evergreen` (timeless) or `current` (news; sources from the last 30 days only). |
| Rulebook | The single versioned definition of the quality criteria. The reflector and the judges each build their prompts from it. |
| Reflector | The LLM step inside the pipeline that critiques drafts and sends revision feedback, up to 2 rounds. |
| Judge | An independent LLM grader (different model family) that decides pass or fail on a mandatory criterion. |
| Mandatory criterion | A blocking quality check (M1, M2, M3, M4, M5). Any failure means the brief does not pass. |
| Passed | A `complete` brief whose effective verdicts on every mandatory criterion are pass. Only passed briefs reach the scriptwriter. |
| Override | A human change to one criterion's verdict, with a required note. The original verdict is kept. |
| Insufficient | Status for a topic without enough credible material: its premise was rejected, or fewer than 8 claims remained after quote verification or cross-check. |
| Error | Status for a run broken by a service failure or interruption, with `error_detail`. |
| Blocking brief | An existing `running` or passed brief whose topic stops a similar new topic from running unless `force` is set. |
| Development / validation / held-out set | The three fixed splits of the 30 test topics (16 / 7 / 7). The held-out set is run only for final assessment. |
| Origin (source) | Where a source really comes from: its registrable domain, with mirrors, syndicated copies and republished press releases grouped as one. |
| Registrable domain | The part of a web address an organisation registers, e.g. `bbc.co.uk` for `news.bbc.co.uk`, derived with the Public Suffix List. |
| Premise check | The plan step's `premise_ok` signal. A topic that is gibberish, too vague, or about something that doesn't exist ends `insufficient`. |
| On-topic flag | The extract step's per-claim `on_topic` signal. Off-topic claims are dropped. |
| Heartbeat | The `heartbeat_at` time a running brief updates at every stage. Without one for 5 minutes, the run counts as dead. |
| Brief origin | `api` for real requests, or `experiment` for evaluation runs. Experiment briefs never block topics or reach the scriptwriter. |
| Effective verdict | A criterion's final verdict: every check row for it must pass (per claim where applicable), unless an override replaces it. |
| Label | Your own pass, fail or unsure judgment on a criterion (per claim for M2/M3), exported from Langfuse into Postgres and used to accept or reject judges. |
| Judge acceptance | A judge is trusted when it has zero false passes and at least 90% agreement with your labels on both the dev and validation sets. |
| Scriptwriter | The agent that turns one passed brief into a script for a 60–120 second vertical reel. |
| Script | The scriptwriter's output for one brief: a message, an arc and an ordered list of frames. In code it's always called a script. |
| Storyboard markdown | A script written out as HyperFrames' `STORYBOARD.md` file: a top block (format, duration, message, arc) and one section per frame. Only this file format is called "storyboard". |
| Frame | One moment of a video in a script: title, duration, scene, voiceover, on-screen text and fact tags. |
| Script form | The structured answer the model fills in (`ScriptForm`: message, arc, frames). Code turns it into the storyboard markdown. |
| Fact tag | The IDs of the brief facts a frame states. A frame that states no fact has none. |
| Review page | A standalone HTML page for one scriptwriter run, showing each script beside its brief with links both ways. It's kept in the git-ignored `reviews/` folder. |
| Code check | A fixed rule code measures exactly on a script (for example "no frame needs more than 3 words a second"), with a pass or fail and a reason on fails. Kept only where no judge would catch the problem. |
| Check result | What one code check returns for one script: its name, pass or fail, the reason on a fail, and the limit it used. |
| Pass rate | For one check on one run: the share of checked scripts that passed, recorded as `<check>_pass_rate`. |
| Answer key | The one set of grades the scriptwriter judges are compared against: the `human-…` scores on graded scripts. A grade counts as the owner's once adopted, whoever wrote it, and is corrected in place when a judge is shown right. |
| Rubric | The written pass/fail rules for each judge and code check (`docs/rubrics/2026-12-01-scriptwriter-rubric.md`). |
| Stress test | Running the real pipeline on topics chosen to be hard for a rubric, so the scriptwriter's real mistakes give the judge tests their fails. Its topics are kept apart from Simone's own test sets. |
| Judge test set | A frozen copy of every script graded for one rubric (`scriptwriter/judges/<judge>/set-<n>`), used by every test of that judge until the owner rebuilds it. |
| Judge test | Running one judge over its test set and comparing it with the answer key: one run while improving its prompt, five runs for the final check that can make it trusted. |
| Flip rate | In a scriptwriter judge's final check, the share of scripts whose five answers are not all the same (bar: at most 5%). |
| Fails caught | Of the scripts the answer key fails, the share the judge also fails. |
| Passes kept | Of the scripts the answer key passes, the share the judge also passes. |
| Trusted judge | A scriptwriter judge whose locked prompt version met every bar in its judge test. Only trusted judges run in experiments. |
| Trusted on few fails | A judge accepted after three stress rounds with fewer than the minimum fails; it is labelled with its fail count until a rebuilt set has enough. |
| Locked prompt version | The judge prompt version (and model) written in config after it passed its test; the only version experiments use. |
| Script job | Writing one board brief's script in the background; its status (writing, ready or failed) lives in the `scripts` table. |
| Video agent | The self-contained code that turns a board script into a video: finding pictures, voicing, timing, rendering and saving. |
| Video job | One run of the video agent for a brief; its status, step and outputs live in the `videos` table. Only one runs at a time. |
| Working folder | A video's hidden folder outside Downloads, where each step saves its output so a retry picks up where it stopped. |
| Picking model | The cheap vision model that chooses, for each frame, the photo that best shows the action, and its focal point. |
| Focal point | Where the subject sits in a photo (x and y from 0 to 1), so the tall 9:16 crop centres on it. |
| Word timings | When each spoken word starts and ends in the voice, from speech-to-text. They set the frame times, and later the captions. |
| Credits file | `credits.txt` beside each video: every picture's title, creator, licence and source (or "AI-generated"), ready for the post's description. |
| Video tools | What making a video needs on the machine: Node 22+, npx, FFmpeg, FFprobe and HyperFrames' Chrome. If one is missing, videos are switched off. |
| Script ready / Video ready | The board's third and fourth columns: a card with a finished script, waiting for Make video, and a card with a finished video. |
| Angle question | The one question a brief is researched to answer and its video answers: the owner's topic word for word if it is a question, otherwise Simone's choice. A topic ending in "?" always counts as the owner's question. |
| Quick scan | Two broad searches at the start of research, used only to choose Simone's angle question, never for facts. |
| Second angle | One retry with a new angle question when Simone's own first angle falls short; never used for the owner's own question. |
| Video style | How a video was made: `photo` (the first CC-photo slideshows), `3d` (scenes written in code, deleted 2026-12-11) or the editorial card look. Old rows keep their style so their credits still show. |
| Label check | A free code check that every fact shown on a card appears in the script or the brief. |
| Cost limit | The most a video may spend across all its attempts: $4 to start, and every Retry allows $4 more. |
| Video lane | The server's one-at-a-time background worker for videos, separate from research and scripts. |

## Editorial stack videos (2026-12-09)

- **Card plan:** the one AI decision per video. It covers each card's kind, headline, photo search and arrow part, and the video's title, parts and key cards.
- **Photo card / text card / number card:** the three card kinds. A photo card holds a real photo or a marked AI image. A text card holds big words only. A number card holds a counting number.
- **Part:** a group of consecutive script frames forming one idea, 3–5 per video. The top tag counts parts ("2 / 5").
- **Pile:** the stack of earlier photo cards peeking out above the current one.
- **Key cards:** the four photo cards that fan out at the end.
- **Photo picker:** the vision step that chooses one of up to 6 Commons candidates, or none.
- **Arrow step:** the vision step that places an arrow tip, then checks it on a zoomed crop.
- **Place label:** where a photo was taken, copied from its Commons text into the credit line.
- **Real clip:** a free-licensed video from Wikimedia Commons (or Pexels, with a key) that a photo card plays instead of a photo. Opus picks it from three stills of each candidate.
- **AI clip:** a short silent video made by Veo 3.1 Lite for a photo card with no real clip, checked by Opus from three frames. Never for a named place, person, border or map.
- **Picture fallback:** the order a photo card tries: real clip, AI clip, Commons photo, AI image, then text card (ADR 0060).

## Publisher (2026-12-15)

- **Publisher:** the agent that drafts a post for a finished video and uploads it to a connected account once the owner clicks.
- **Login attempt:** one press of Connect, valid for ten minutes.
- **Waiting login:** a finished login to a different channel, kept ten minutes until the owner presses Switch.
- **Pretend Google:** the local stand-in for Google and YouTube used in tests.
- **Connected account:** a platform login Simone may post with. For YouTube it is one remembered channel.
- **Post:** one video's entry on one platform, from draft to posted. At most one per video and platform.
- **Draft:** the title and description Simone writes for a post. A post can have many drafts over time (Write again); a new draft replaces the text only once it is finished, and a failed one leaves the old text.
- **Review panel:** where the owner checks and edits a draft before posting it.
- **Credits line:** the fixed last line of a description when CC BY pictures are used: edited, credited on screen, licence links.
- **Cover:** the still that represents a Short, picked from the video and set after YouTube finishes processing.
- **Upload address:** the address YouTube gives for one upload, saved first so Retry can ask what arrived.
- **Posting lane:** the one-at-a-time background worker for posts, separate from the video lane.
