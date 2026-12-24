"""The real card-video services are built from the settings without any network call, with
the card job's working folder, cost limit and trace."""

from agents.video.cards.card_video_services import connect_card_services
from core.finished_video_store import LocalFolderVideoStore
from tests.api.test_briefs_api import make_settings


def test_the_services_are_built_from_the_settings() -> None:
    settings = make_settings()
    services = connect_card_services(settings)
    deps = services.job_deps
    assert deps.video_work_dir == settings.video_work_dir
    assert isinstance(deps.video_store, LocalFolderVideoStore)
    assert deps.video_store.root == settings.videos_dir
    assert deps.cost_limit_usd == settings.video_cost_limit_usd
    assert callable(services.send_pending_traces_to_langfuse)
