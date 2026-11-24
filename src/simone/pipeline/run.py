"""Pipeline entry points. The stub marks every brief as an error until the real pipeline lands."""

import logging
from collections.abc import Callable

from simone.config import PINS
from simone.db.briefs_repo import finish_brief
from simone.db.connection import SessionFactory

logger = logging.getLogger(__name__)

# (brief_id, topic) -> None. Implementations never raise.
PipelineRunner = Callable[[str, str], None]


def run_stub_pipeline(session_factory: SessionFactory) -> PipelineRunner:
    """Build a runner that finishes the brief as ``error: pipeline not implemented``."""

    def run(brief_id: str, topic: str) -> None:
        del topic
        try:
            with session_factory() as session:
                finish_brief(
                    session,
                    brief_id,
                    status="error",
                    passed=None,
                    brief=None,
                    error_detail="pipeline not implemented",
                    rulebook_version=None,
                    pins=PINS,
                )
        except Exception:
            logger.exception("stub pipeline failed for %s", brief_id)

    return run
