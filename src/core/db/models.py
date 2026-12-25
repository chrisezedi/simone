"""SQLModel tables: the Feature 1 subset of the target schema (docs/specs, "Schema Changes").

Alembic autogenerates migrations from ``SQLModel.metadata``. Every CHECK constraint is named, and
CHECKs are reviewed by hand in the revision because autogenerate does not detect them.
"""

from datetime import datetime
from decimal import Decimal

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ENUM, JSONB
from sqlmodel import Field, SQLModel

brief_status = ENUM("running", "complete", "insufficient", "error", name="brief_status")
topic_type = ENUM("evergreen", "current", name="topic_type")
brief_origin = ENUM("api", "experiment", name="brief_origin")
script_status = ENUM("writing", "ready", "failed", name="script_status")
video_status = ENUM("making", "ready", "failed", "waiting", name="video_status")
video_step = ENUM(
    "voicing",
    "timing",
    "planning",
    "making_pictures",
    "writing_chapters",
    "checking",
    "rendering",
    "saving",
    name="video_step",
)
video_style = ENUM("photo", "3d", "editorial", name="video_style")
social_platform = ENUM("youtube", name="social_platform")
post_draft_status = ENUM("writing", "ready", "failed", name="post_draft_status")
post_privacy = ENUM("public", "unlisted", "private", name="post_privacy")
delivery_platform = ENUM("youtube", "instagram", name="delivery_platform")
delivery_status = ENUM("posting", "posted", "failed", name="delivery_status")


def _timestamp() -> sa.Column[datetime]:
    return sa.Column(sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())


class BriefRow(SQLModel, table=True):
    __tablename__ = "briefs"
    __table_args__ = (
        sa.CheckConstraint("char_length(topic) BETWEEN 1 AND 200", name="ck_briefs_topic_length"),
        sa.CheckConstraint(
            "(status = 'complete') = (passed IS NOT NULL)", name="ck_briefs_passed_iff_complete"
        ),
        sa.CheckConstraint(
            "(status = 'complete') = (brief IS NOT NULL)", name="ck_briefs_brief_iff_complete"
        ),
        sa.CheckConstraint(
            "status <> 'running' OR heartbeat_at IS NOT NULL",
            name="ck_briefs_running_has_heartbeat",
        ),
        sa.CheckConstraint(
            "status = 'running' OR current_step IS NULL",
            name="ck_briefs_step_only_while_running",
        ),
        # One-way: a finished brief may have NULL (an old row whose finish time is unknown).
        sa.CheckConstraint(
            "status <> 'running' OR finished_at IS NULL",
            name="ck_briefs_running_not_finished",
        ),
        sa.CheckConstraint("angle_source IN ('owner', 'simone')", name="ck_briefs_angle_source"),
        sa.CheckConstraint("angle_attempt IN (1, 2)", name="ck_briefs_angle_attempt"),
        sa.Index("idx_briefs_status", "origin", "status", "passed"),
        sa.Index("idx_briefs_updated_at", "updated_at"),
    )

    id: str = Field(primary_key=True, sa_type=sa.Text)  # "b_<ulid>"
    topic: str = Field(sa_type=sa.Text)  # trimmed
    origin: str = Field(sa_column=sa.Column(brief_origin, nullable=False))
    topic_type: str | None = Field(default=None, sa_column=sa.Column(topic_type))
    status: str = Field(sa_column=sa.Column(brief_status, nullable=False))
    passed: bool | None = None  # only when status = 'complete'
    error_detail: str | None = Field(default=None, sa_type=sa.Text)
    brief: dict[str, object] | None = Field(
        default=None, sa_column=sa.Column(JSONB(none_as_null=True))
    )
    schema_version: int
    rulebook_version: int | None = None
    pins: dict[str, object] | None = Field(
        default=None, sa_column=sa.Column(JSONB(none_as_null=True))
    )
    # NULL = the facts were not judged; else the judge versions: {"M2": {...}, "M3": {...}}.
    judged_with: dict[str, object] | None = Field(
        default=None, sa_column=sa.Column(JSONB(none_as_null=True))
    )
    langfuse_trace_id: str | None = Field(default=None, sa_type=sa.Text)
    heartbeat_at: datetime | None = Field(
        default=None, sa_column=sa.Column(sa.DateTime(timezone=True))
    )  # liveness; null unless running
    # The board step a running brief is on (agents.research.pipeline.steps); NULL once the run ends.
    current_step: str | None = Field(default=None, sa_type=sa.Text)
    # When the run ended: set once with its ending, never changed after; NULL while running or
    # when unknown (an old brief with no ending event).
    finished_at: datetime | None = Field(
        default=None, sa_column=sa.Column(sa.DateTime(timezone=True))
    )
    # The question the brief is researched to answer (ADR 0040), saved as soon as it is known so
    # the board can show it while the brief runs; NULL on old briefs. ``owner``: the topic was
    # the owner's question; ``simone``: Simone picked it. ``angle_attempt`` is 1, or 2 for
    # Simone's second angle, which also records the first one and why it failed (ADR 0042).
    angle_question: str | None = Field(default=None, sa_type=sa.Text)
    angle_source: str | None = Field(default=None, sa_type=sa.Text)
    angle_attempt: int | None = None
    first_angle_question: str | None = Field(default=None, sa_type=sa.Text)
    first_angle_failure: str | None = Field(default=None, sa_type=sa.Text)
    # The brief that the board's Retry started in this failed brief's place; NULL until retried.
    # A retried brief leaves the board but stays in the database (its verdicts are kept).
    retried_as_brief_id: str | None = Field(
        default=None,
        sa_column=sa.Column(sa.Text, sa.ForeignKey("briefs.id", ondelete="SET NULL")),
    )
    # When the owner pressed Move to Issues on the board; NULL while the card is not in Issues.
    # Set once: pressing it again keeps the first time.
    moved_to_issues_at: datetime | None = Field(
        default=None, sa_column=sa.Column(sa.DateTime(timezone=True))
    )
    # The owner's one note on the card, for Claude to read when asked; NULL when there is none
    # (an empty note is saved as NULL). ``owner_note_addressed``: the owner ticked Addressed.
    owner_note: str | None = Field(default=None, sa_type=sa.Text)
    owner_note_addressed: bool = Field(
        default=False,
        sa_column=sa.Column(sa.Boolean, server_default=sa.false(), nullable=False),
    )
    created_at: datetime = Field(sa_column=_timestamp())
    updated_at: datetime = Field(sa_column=_timestamp())


class VerdictRecordRow(SQLModel, table=True):
    """A stored verdict (the repo's ``VerdictRow`` is the input shape)."""

    __tablename__ = "verdicts"
    __table_args__ = (
        sa.CheckConstraint("criterion IN ('M1','M2','M3')", name="ck_verdicts_criterion"),
        sa.CheckConstraint("source IN ('code','judge')", name="ck_verdicts_source"),
        sa.CheckConstraint("verdict IN ('pass','fail','unsure')", name="ck_verdicts_verdict"),
        sa.CheckConstraint(
            "outcome IS NULL OR outcome IN ('kept','unsure','removed')",
            name="ck_verdicts_outcome",
        ),
        # Outcome may be NULL only on an error brief, for facts judged before the failure.
        sa.CheckConstraint(
            "source <> 'judge' OR (claim_id IS NOT NULL AND judge_model IS NOT NULL "
            "AND fact IS NOT NULL)",
            name="ck_verdicts_judge_rows_complete",
        ),
        sa.Index("idx_verdicts_brief", "brief_id", "criterion", "source", "claim_id", "created_at"),
    )

    id: int | None = Field(
        default=None,
        sa_column=sa.Column(sa.BigInteger, sa.Identity(always=True), primary_key=True),
    )
    brief_id: str = Field(
        sa_column=sa.Column(sa.Text, sa.ForeignKey("briefs.id", ondelete="CASCADE"), nullable=False)
    )
    criterion: str = Field(sa_type=sa.Text)
    source: str = Field(sa_type=sa.Text)
    claim_id: str | None = Field(default=None, sa_type=sa.Text)  # per-claim criteria; else NULL
    verdict: str | None = Field(default=None, sa_type=sa.Text)  # NULL judge row: refused/cut off
    reason: str | None = Field(default=None, sa_type=sa.Text)
    rulebook_version: int
    judge_model: str | None = Field(default=None, sa_type=sa.Text)
    judge_provider: str | None = Field(default=None, sa_type=sa.Text)  # NULL for Jev
    prompt_version: str | None = Field(default=None, sa_type=sa.Text)  # NULL for Jev
    judge_sources: list[object] | None = Field(
        default=None, sa_column=sa.Column(JSONB(none_as_null=True))
    )
    outcome: str | None = Field(default=None, sa_type=sa.Text)  # the fact's gate outcome
    fact: dict[str, object] | None = Field(
        default=None, sa_column=sa.Column(JSONB(none_as_null=True))
    )  # snapshot of the fact as judged
    created_at: datetime = Field(sa_column=_timestamp())


class BriefEventRow(SQLModel, table=True):
    __tablename__ = "brief_events"
    __table_args__ = (
        sa.CheckConstraint(
            "kind IN ('created','status_changed','judged')", name="ck_brief_events_kind"
        ),
        sa.Index("idx_events_brief", "brief_id", "created_at"),
    )

    id: int | None = Field(
        default=None,
        sa_column=sa.Column(sa.BigInteger, sa.Identity(always=True), primary_key=True),
    )
    brief_id: str = Field(
        sa_column=sa.Column(sa.Text, sa.ForeignKey("briefs.id", ondelete="CASCADE"), nullable=False)
    )
    kind: str = Field(sa_type=sa.Text)
    detail: dict[str, object] | None = Field(
        default=None, sa_column=sa.Column(JSONB(none_as_null=True))
    )
    created_at: datetime = Field(sa_column=_timestamp())


class SourcePageRow(SQLModel, table=True):
    """The page text Simone read for one source of a run, saved for the M2 eval to check quotes
    against exactly what Simone saw (owner, 2026-11-26). Saved right after search."""

    __tablename__ = "source_pages"

    brief_id: str = Field(
        sa_column=sa.Column(
            sa.Text, sa.ForeignKey("briefs.id", ondelete="CASCADE"), primary_key=True
        )
    )
    source_id: str = Field(sa_column=sa.Column(sa.Text, primary_key=True))
    url: str = Field(sa_type=sa.Text)
    text: str = Field(sa_type=sa.Text)
    saved_at: datetime = Field(sa_column=_timestamp())


class ScriptRow(SQLModel, table=True):
    """The script written for one board brief (ADR 0033): a job with its own status, so a
    restart that cuts it off marks the script failed and never touches the brief."""

    __tablename__ = "scripts"
    __table_args__ = (
        sa.CheckConstraint(
            "(status = 'ready') = (script IS NOT NULL) "
            "AND (status = 'ready') = (storyboard_markdown IS NOT NULL)",
            name="ck_scripts_script_iff_ready",
        ),
        sa.CheckConstraint(
            "(status = 'failed') = (failure_reason IS NOT NULL)",
            name="ck_scripts_reason_iff_failed",
        ),
        sa.CheckConstraint(
            "(status <> 'writing') = (finished_at IS NOT NULL)",
            name="ck_scripts_finished_iff_not_writing",
        ),
        sa.CheckConstraint(
            "status <> 'ready' OR (prompt_version IS NOT NULL AND model IS NOT NULL)",
            name="ck_scripts_ready_has_prompt_and_model",
        ),
        sa.UniqueConstraint("brief_id", name="uq_scripts_brief_id"),  # one script per brief
    )

    id: int | None = Field(
        default=None,
        sa_column=sa.Column(sa.BigInteger, sa.Identity(always=True), primary_key=True),
    )
    brief_id: str = Field(
        sa_column=sa.Column(sa.Text, sa.ForeignKey("briefs.id", ondelete="CASCADE"), nullable=False)
    )
    status: str = Field(sa_column=sa.Column(script_status, nullable=False))
    # The ScriptForm as JSON, and the STORYBOARD.md text written from it; both set iff ready.
    script: dict[str, object] | None = Field(
        default=None, sa_column=sa.Column(JSONB(none_as_null=True))
    )
    storyboard_markdown: str | None = Field(default=None, sa_type=sa.Text)
    prompt_name: str = Field(sa_type=sa.Text)  # names every prompt file the script was written with
    prompt_version: int | None = None  # set once the job has fetched the prompt
    model: str | None = Field(default=None, sa_type=sa.Text)  # set when the job starts writing
    failure_reason: str | None = Field(default=None, sa_type=sa.Text)  # plain words; iff failed
    cost_usd: Decimal | None = Field(default=None, sa_column=sa.Column(sa.Numeric))
    duration_seconds: float | None = Field(default=None, sa_column=sa.Column(sa.Float))
    langfuse_trace_id: str | None = Field(default=None, sa_type=sa.Text)
    started_at: datetime = Field(sa_column=_timestamp())
    finished_at: datetime | None = Field(
        default=None, sa_column=sa.Column(sa.DateTime(timezone=True))
    )  # set iff the script is no longer writing
    created_at: datetime = Field(sa_column=_timestamp())
    updated_at: datetime = Field(sa_column=_timestamp())


class VideoRow(SQLModel, table=True):
    """The video made from one board brief's script (ADRs 0034-0038; 3D videos spec): a job with
    its own status and step. Videos wait their turn (``waiting``); only one may be ``making`` at
    a time (``ux_videos_one_making``)."""

    __tablename__ = "videos"
    __table_args__ = (
        sa.CheckConstraint(
            "(status = 'making') = (current_step IS NOT NULL)",
            name="ck_videos_step_iff_making",
        ),
        sa.CheckConstraint(
            "(status = 'failed') = (failed_step IS NOT NULL) "
            "AND (status = 'failed') = (failure_reason IS NOT NULL)",
            name="ck_videos_failed_fields_iff_failed",
        ),
        sa.CheckConstraint(
            "(status = 'ready') = (folder_path IS NOT NULL) "
            "AND (status = 'ready') = (video_path IS NOT NULL) "
            "AND (status = 'ready') = (credits IS NOT NULL)",
            name="ck_videos_outputs_iff_ready",
        ),
        sa.CheckConstraint(
            "(status IN ('ready', 'failed')) = (finished_at IS NOT NULL)",
            name="ck_videos_finished_iff_done",
        ),
        sa.CheckConstraint(
            "chapters_done IS NULL OR (chapters_done >= 0 AND chapter_count IS NOT NULL "
            "AND chapters_done <= chapter_count)",
            name="ck_videos_chapters",
        ),
        sa.CheckConstraint(
            "cost_anthropic_usd >= 0 AND cost_openrouter_usd >= 0 AND cost_limit_usd > 0",
            name="ck_videos_costs",
        ),
        sa.UniqueConstraint("brief_id", name="uq_videos_brief_id"),  # one video per brief
        # At most one row may be making: every making row would index the same constant.
        sa.Index(
            "ux_videos_one_making",
            sa.text("(true)"),
            unique=True,
            postgresql_where=sa.text("status = 'making'"),
        ),
    )

    id: int | None = Field(
        default=None,
        sa_column=sa.Column(sa.BigInteger, sa.Identity(always=True), primary_key=True),
    )
    brief_id: str = Field(
        sa_column=sa.Column(sa.Text, sa.ForeignKey("briefs.id", ondelete="CASCADE"), nullable=False)
    )
    script_id: int = Field(
        sa_column=sa.Column(
            sa.BigInteger, sa.ForeignKey("scripts.id", ondelete="CASCADE"), nullable=False
        )
    )
    status: str = Field(sa_column=sa.Column(video_status, nullable=False))
    style: str = Field(  # "photo" (the first videos), "3d", or "editorial" (ADR 0056)
        default="editorial",
        sa_column=sa.Column(video_style, server_default="editorial", nullable=False),
    )
    current_step: str | None = Field(default=None, sa_column=sa.Column(video_step))  # iff making
    failed_step: str | None = Field(default=None, sa_column=sa.Column(video_step))  # iff failed
    failure_reason: str | None = Field(default=None, sa_type=sa.Text)  # plain words; iff failed
    working_dir: str = Field(sa_type=sa.Text)  # the hidden working folder for this brief
    # No longer written: the video library folder is in ``folder_path`` (kept for old rows).
    saved_folder_path: str | None = Field(default=None, sa_type=sa.Text)
    folder_path: str | None = Field(default=None, sa_type=sa.Text)  # iff ready
    video_path: str | None = Field(default=None, sa_type=sa.Text)  # iff ready
    # One entry per frame (a photo's credit, or the AI model that made the picture); iff ready.
    credits: list[object] | None = Field(
        default=None, sa_column=sa.Column(JSONB(none_as_null=True))
    )
    notes: list[object] | None = Field(  # e.g. "Frame 7: closest photo used, not a perfect fit"
        default=None, sa_column=sa.Column(JSONB(none_as_null=True))
    )
    part_names: list[object] | None = Field(  # 3D only: e.g. ["Piston", "Connecting rod"]
        default=None, sa_column=sa.Column(JSONB(none_as_null=True))
    )
    # [{word, start, end}] from speech-to-text, saved for captions later; NULL until then.
    word_timings: list[object] | None = Field(
        default=None, sa_column=sa.Column(JSONB(none_as_null=True))
    )
    cost_usd: Decimal | None = Field(default=None, sa_column=sa.Column(sa.Numeric))  # the total
    # "Writing chapter <done> of <count>"; NULL until the plan is made.
    chapter_count: int | None = Field(default=None, sa_column=sa.Column(sa.Integer))
    chapters_done: int | None = Field(default=None, sa_column=sa.Column(sa.Integer))
    # Across every attempt, split by who pays; the limit is raised by each Retry.
    cost_anthropic_usd: Decimal = Field(
        default=Decimal(0),
        sa_column=sa.Column(sa.Numeric(10, 4), server_default="0", nullable=False),
    )
    cost_openrouter_usd: Decimal = Field(
        default=Decimal(0),
        sa_column=sa.Column(sa.Numeric(10, 4), server_default="0", nullable=False),
    )
    cost_limit_usd: Decimal = Field(
        default=Decimal(3),
        sa_column=sa.Column(sa.Numeric(10, 4), server_default="3", nullable=False),
    )
    stop_requested: bool = Field(  # the board's Stop button; the running job reads it
        default=False,
        sa_column=sa.Column(sa.Boolean, server_default=sa.false(), nullable=False),
    )
    render_seconds: float | None = Field(default=None, sa_column=sa.Column(sa.Float))
    earlier_tries_seconds: float = Field(  # how long the tries before the latest one worked
        default=0.0, sa_column=sa.Column(sa.Float, server_default="0", nullable=False)
    )
    file_bytes: int | None = Field(default=None, sa_column=sa.Column(sa.BigInteger))
    langfuse_trace_id: str | None = Field(default=None, sa_type=sa.Text)
    started_at: datetime = Field(sa_column=_timestamp())
    finished_at: datetime | None = Field(
        default=None, sa_column=sa.Column(sa.DateTime(timezone=True))
    )  # set iff the video is no longer making
    created_at: datetime = Field(sa_column=_timestamp())
    updated_at: datetime = Field(sa_column=_timestamp())


class ConnectedAccountRow(SQLModel, table=True):
    """The login Simone holds for one social platform: one row per platform. The refresh token
    is empty once Google refuses it; a channel may have no handle."""

    __tablename__ = "connected_accounts"

    platform: str = Field(sa_column=sa.Column(social_platform, primary_key=True))
    channel_id: str = Field(sa_type=sa.Text)
    channel_title: str = Field(sa_type=sa.Text)
    channel_handle: str | None = Field(default=None, sa_type=sa.Text)
    refresh_token: str | None = Field(default=None, sa_type=sa.Text)
    login_expires_at: datetime | None = Field(
        default=None, sa_column=sa.Column(sa.DateTime(timezone=True))
    )
    connected_at: datetime = Field(sa_column=_timestamp())
    updated_at: datetime = Field(sa_column=_timestamp())


class PostRow(SQLModel, table=True):
    """The post Simone prepares for one finished video: the text the owner reviews and edits,
    the same for every platform. ``draft_status`` is the life of the latest draft being written.
    How posting went on each platform is in ``PostDeliveryRow``."""

    __tablename__ = "posts"
    __table_args__ = (
        sa.CheckConstraint(
            "(draft_status = 'failed') = (draft_failure_reason IS NOT NULL)",
            name="ck_posts_failure_reason_iff_draft_failed",
        ),
        sa.CheckConstraint("char_length(title) <= 100", name="ck_posts_title_length"),
        sa.CheckConstraint("char_length(description) <= 5000", name="ck_posts_description_length"),
        sa.CheckConstraint("draft_cost_usd >= 0", name="ck_posts_draft_cost_not_negative"),
        sa.UniqueConstraint("video_id", name="uq_posts_video_id"),
    )

    id: int | None = Field(
        default=None,
        sa_column=sa.Column(sa.BigInteger, sa.Identity(always=True), primary_key=True),
    )
    video_id: int = Field(
        sa_column=sa.Column(
            sa.BigInteger, sa.ForeignKey("videos.id", ondelete="CASCADE"), nullable=False
        )
    )
    draft_status: str = Field(sa_column=sa.Column(post_draft_status, nullable=False))
    draft_failure_reason: str | None = Field(default=None, sa_type=sa.Text)  # iff failed
    title: str = Field(sa_type=sa.Text)  # at most 100 characters
    description: str = Field(sa_type=sa.Text)  # at most 5,000 characters
    credits_line: str | None = Field(default=None, sa_type=sa.Text)  # None when not needed
    edited_by_owner: bool = Field(
        default=False,
        sa_column=sa.Column(sa.Boolean, server_default=sa.false(), nullable=False),
    )
    has_ai_content: bool = Field(
        default=False,
        sa_column=sa.Column(sa.Boolean, server_default=sa.false(), nullable=False),
    )
    numbers_to_check: list[object] = Field(
        default_factory=list,
        sa_column=sa.Column(JSONB, server_default=sa.text("'[]'::jsonb"), nullable=False),
    )
    privacy: str = Field(
        default="public",
        sa_column=sa.Column(post_privacy, server_default="public", nullable=False),
    )
    draft_cost_usd: Decimal = Field(  # adds up across every draft
        default=Decimal(0),
        sa_column=sa.Column(sa.Numeric(10, 6), server_default="0", nullable=False),
    )
    prompt_version: int | None = None  # of the latest draft
    model: str | None = Field(default=None, sa_type=sa.Text)
    langfuse_trace_id: str | None = Field(default=None, sa_type=sa.Text)
    created_at: datetime = Field(sa_column=_timestamp())
    updated_at: datetime = Field(sa_column=_timestamp())


class PostDeliveryRow(SQLModel, table=True):
    """One post on one platform: being sent, there, or why it isn't. No row means it was never
    sent there. ``started_at`` tells one try from a later one."""

    __tablename__ = "post_deliveries"
    __table_args__ = (
        sa.CheckConstraint(
            "(status = 'failed') = (failure_reason IS NOT NULL)",
            name="ck_post_deliveries_reason_iff_failed",
        ),
        sa.CheckConstraint(
            "(status = 'posted') = (address IS NOT NULL) "
            "AND (status = 'posted') = (posted_at IS NOT NULL)",
            name="ck_post_deliveries_address_and_time_iff_posted",
        ),
        sa.CheckConstraint(
            "(instagram_container_id IS NULL) = (instagram_container_account_id IS NULL)",
            name="ck_post_deliveries_container_has_account",
        ),
        sa.CheckConstraint(
            "status <> 'posted' OR NOT may_already_be_posted",
            name="ck_post_deliveries_not_unsure_when_posted",
        ),
        sa.UniqueConstraint("post_id", "platform", name="uq_post_deliveries_post_id_platform"),
    )

    id: int | None = Field(
        default=None,
        sa_column=sa.Column(sa.BigInteger, sa.Identity(always=True), primary_key=True),
    )
    post_id: int = Field(
        sa_column=sa.Column(
            sa.BigInteger, sa.ForeignKey("posts.id", ondelete="CASCADE"), nullable=False
        )
    )
    platform: str = Field(sa_column=sa.Column(delivery_platform, nullable=False))
    status: str = Field(sa_column=sa.Column(delivery_status, nullable=False))
    # The video's id there. A posted reel can have none: its publish answer was lost.
    platform_post_id: str | None = Field(default=None, sa_type=sa.Text)
    address: str | None = Field(default=None, sa_type=sa.Text)  # iff posted
    # Instagram's container that Simone tried to publish, and the account it belongs to. While
    # they are here, Simone must ask Instagram about that container before posting again.
    instagram_container_id: str | None = Field(default=None, sa_type=sa.Text)
    instagram_container_account_id: str | None = Field(default=None, sa_type=sa.Text)
    failure_reason: str | None = Field(default=None, sa_type=sa.Text)  # iff failed, plain words
    # A try may have worked and Simone can't find out (YouTube). It stays until a try ends posted.
    may_already_be_posted: bool = Field(
        default=False,
        sa_column=sa.Column(sa.Boolean, server_default=sa.false(), nullable=False),
    )
    started_at: datetime = Field(sa_column=_timestamp())  # the latest try's
    posted_at: datetime | None = Field(
        default=None, sa_column=sa.Column(sa.DateTime(timezone=True), nullable=True)
    )
    created_at: datetime = Field(sa_column=_timestamp())
    updated_at: datetime = Field(sa_column=_timestamp())
