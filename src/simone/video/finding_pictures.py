"""Step 1, finding pictures (ADR 0036): one picture per frame, saved in the working folder.

For each frame that has no saved picture yet:
1. the picking model writes a photo search and a broader one;
2. Openverse is searched; when the first search finds fewer than 5 photos, the broader one runs
   too (at most 2 searches a frame);
3. at most 8 candidates, tall or large photos first, go to the picking model as thumbnails;
4. if it says its best photo shows the frame, that photo is downloaded (fetched again once if
   the first download fails) and checked;
5. otherwise an AI picture is made, tried twice, and marked as AI;
6. if both AI tries fail, the closest real photo is used and noted;
7. if there is no picture at all, the step fails for that frame.

Each picture is checked (it opens, is a JPEG, PNG or WebP, and is at least 600 px on its shorter
side) and saved in one piece, then its choice and credit are saved next to it. A retry reuses
every frame already saved and finds only the missing ones (ADR 0035).
"""

import base64
import logging
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from pydantic import ValidationError

from simone.llm.errors import LLMCallError
from simone.tracing import RunSpan
from simone.video.film_frames import FilmFrame
from simone.video.frame_pictures import FramePicture, PhotoCredit, PictureKind
from simone.video.media_checks import (
    PICTURE_EXTENSION_BY_CODEC,
    ProbedMedia,
    picture_extension,
    picture_problem,
)
from simone.video.openrouter_media_client import GeneratedPicture, MediaCallError
from simone.video.openverse_client import (
    DownloadedFile,
    OpenverseLimitReachedError,
    OpenversePhoto,
    OpenverseUnavailableError,
)
from simone.video.picture_chooser import PhotoPick, PhotoSearches
from simone.video.video_steps import VideoStepError, VideoStoppedError
from simone.video.video_working_folder import (
    VideoWorkingFolder,
    move_into_place,
    partial_path_for,
    save_bytes_in_one_piece,
    save_text_in_one_piece,
)

logger = logging.getLogger(__name__)

BROADER_SEARCH_BELOW = 5  # fewer photos than this from the first search -> a broader search
MAX_CANDIDATES = 8
MIN_SHORT_SIDE_PX = 600
PICTURE_FILE_TYPES = frozenset({"jpg", "jpeg", "png", "webp"})
AI_PICTURE_TRIES = 2
PHOTO_DOWNLOAD_TRIES = 2
THUMBNAIL_DOWNLOADS_AT_ONCE = 4
CENTRE = 0.5

AI_PICTURE_STYLE = (
    "A natural, realistic photograph, as if taken on a phone. Vertical 9:16 framing, the "
    "subject in the middle of the frame, soft natural light. No text, letters, numbers, "
    "labels, maps or logos anywhere in the picture."
)


class PhotoLibrary(Protocol):
    """Openverse (``OpenverseClient``); tests pass a fake."""

    def search_photos(self, phrase: str) -> list[OpenversePhoto]: ...
    def download(self, url: str) -> DownloadedFile | None: ...


class PictureChooser(Protocol):
    """The picking model (``ModelPictureChooser``); tests pass a fake."""

    def write_photo_searches(self, frame: FilmFrame) -> PhotoSearches: ...
    def pick_photo(self, frame: FilmFrame, thumbnails: Sequence[str]) -> PhotoPick: ...


class PictureMaker(Protocol):
    """Makes AI pictures (``OpenRouterMediaClient``); tests pass a fake."""

    def make_picture(self, prompt: str, model: str) -> GeneratedPicture: ...


@dataclass(frozen=True)
class PictureFindingTools:
    library: PhotoLibrary
    chooser: PictureChooser
    picture_maker: PictureMaker
    ai_picture_model: str
    probe: Callable[[Path], ProbedMedia | None]  # media_checks.probe_media; tests pass a fake


# --- the step -------------------------------------------------------------------------------


def find_pictures(
    frames: Sequence[FilmFrame],
    folder: VideoWorkingFolder,
    tools: PictureFindingTools,
    trace: RunSpan,
    *,
    should_stop: Callable[[], bool],
    on_frame_found: Callable[[FramePicture], None],
) -> list[FramePicture]:
    """A checked picture for every frame, reusing the ones already saved. A photo already
    used for one frame isn't used again for another."""
    saved_pictures = {
        frame.number: saved_frame_picture(frame.number, folder, tools.probe) for frame in frames
    }
    used_photo_ids = {
        picture.credit.openverse_id
        for picture in saved_pictures.values()
        if picture is not None and picture.credit is not None
    }
    pictures: list[FramePicture] = []
    for frame in frames:
        picture = saved_pictures[frame.number]
        if picture is None:
            if should_stop():
                raise VideoStoppedError
            picture = find_picture_for_frame(frame, folder, tools, trace, used_photo_ids)
            if picture.credit is not None:
                used_photo_ids.add(picture.credit.openverse_id)
        pictures.append(picture)
        on_frame_found(picture)
    return pictures


def pictures_already_found(
    frames: Sequence[FilmFrame], folder: VideoWorkingFolder, tools: PictureFindingTools
) -> list[FramePicture] | None:
    """Every frame's saved picture when all of them are saved and pass their check."""
    pictures: list[FramePicture] = []
    for frame in frames:
        saved = saved_frame_picture(frame.number, folder, tools.probe)
        if saved is None:
            return None
        pictures.append(saved)
    return pictures


def saved_frame_picture(
    frame_number: int, folder: VideoWorkingFolder, probe: Callable[[Path], ProbedMedia | None]
) -> FramePicture | None:
    """The frame's saved choice, when it and its picture are saved and the picture passes its
    check. A choice whose picture is missing or broken counts as not saved."""
    try:
        choice = FramePicture.model_validate_json(
            folder.picture_choice_path(frame_number).read_bytes()
        )
    except (OSError, ValidationError):
        return None
    picture = folder.pictures_dir / choice.file_name
    if not picture.is_file() or picture_problem(probe(picture)) is not None:
        logger.warning(
            "frame %d's saved picture is missing or broken; finding it again", frame_number
        )
        return None
    return choice


# --- one frame ------------------------------------------------------------------------------


def find_picture_for_frame(
    frame: FilmFrame,
    folder: VideoWorkingFolder,
    tools: PictureFindingTools,
    trace: RunSpan,
    used_photo_ids: set[str],
) -> FramePicture:
    """Find, check and save one frame's picture, in the fallback order above, never using a
    photo another frame already uses."""
    searches = _write_searches(frame, tools)
    phrases = [searches.search_phrase, searches.broader_search_phrase]
    found = search_with_broadening(tools.library, searches, frame.number)
    photos = [photo for photo in found if photo.id not in used_photo_ids]
    candidates_with_thumbnails = _with_thumbnails(choose_candidates(photos), tools.library)
    pick = _pick(frame, candidates_with_thumbnails, tools)
    ranked = [candidate for candidate, _ in candidates_with_thumbnails]

    if pick is not None and pick.best_photo_shows_the_frame:
        best = ranked[pick.best_photo_number - 1]
        saved = _save_photo(frame, best, "photo", pick, phrases, folder, tools)
        if saved is not None:
            return saved

    for try_number in range(1, AI_PICTURE_TRIES + 1):
        saved = _save_ai_picture(frame, phrases, folder, tools, trace, try_number)
        if saved is not None:
            return saved

    closest_first = _closest_first(ranked, pick)
    for candidate in closest_first:
        focal = pick if pick is not None and candidate is closest_first[0] else None
        saved = _save_photo(frame, candidate, "closest_photo", focal, phrases, folder, tools)
        if saved is not None:
            return saved
    raise VideoStepError("finding_pictures", f"Couldn't find a picture for frame {frame.number}")


def _write_searches(frame: FilmFrame, tools: PictureFindingTools) -> PhotoSearches:
    try:
        return tools.chooser.write_photo_searches(frame)
    except LLMCallError as model_error:
        logger.error("frame %d's photo search: %s", frame.number, model_error.error_detail())
        raise VideoStepError(
            "finding_pictures",
            f"Couldn't find the pictures: the picking model didn't answer for frame {frame.number}",
        ) from None


def search_with_broadening(
    library: PhotoLibrary, searches: PhotoSearches, frame_number: int
) -> list[OpenversePhoto]:
    """The first search's photos, plus a broader search's when it found fewer than 5."""
    photos = _search(library, searches.search_phrase, frame_number)
    broader = searches.broader_search_phrase
    if len(photos) < BROADER_SEARCH_BELOW and broader and broader != searches.search_phrase:
        seen = {photo.id for photo in photos}
        photos += [p for p in _search(library, broader, frame_number) if p.id not in seen]
    return photos


def _search(library: PhotoLibrary, phrase: str, frame_number: int) -> list[OpenversePhoto]:
    try:
        return library.search_photos(phrase)
    except OpenverseLimitReachedError:
        raise VideoStepError(
            "finding_pictures", "Openverse's search limit was reached. Try again later"
        ) from None
    except OpenverseUnavailableError:
        raise VideoStepError(
            "finding_pictures",
            f"Couldn't find the pictures: Openverse didn't answer for frame {frame_number}",
        ) from None


def choose_candidates(photos: Sequence[OpenversePhoto]) -> list[OpenversePhoto]:
    """At most 8 photos for the picking model: only usable ones (a picture file type, big
    enough when Openverse knows the size), tall photos first, then the largest."""
    usable = [photo for photo in photos if _is_usable(photo)]
    usable.sort(key=_candidate_rank, reverse=True)
    return usable[:MAX_CANDIDATES]


def _is_usable(photo: OpenversePhoto) -> bool:
    if not photo.url or not photo.thumbnail:
        return False
    if photo.filetype is not None and photo.filetype.lower() not in PICTURE_FILE_TYPES:
        return False
    if photo.width is not None and photo.height is not None:
        return min(photo.width, photo.height) >= MIN_SHORT_SIDE_PX
    return True


def _candidate_rank(photo: OpenversePhoto) -> tuple[bool, bool, int]:
    if photo.width is None or photo.height is None:
        return (False, False, 0)  # size unknown: last
    return (True, photo.height > photo.width, photo.width * photo.height)


def _with_thumbnails(
    candidates: Sequence[OpenversePhoto], library: PhotoLibrary
) -> list[tuple[OpenversePhoto, str]]:
    """Each candidate whose thumbnail downloaded, with it as a data URL (the picking model is
    sent the pictures themselves, not links it would have to fetch)."""
    if not candidates:
        return []
    with ThreadPoolExecutor(max_workers=THUMBNAIL_DOWNLOADS_AT_ONCE) as pool:
        thumbnails = list(pool.map(lambda photo: _thumbnail(photo, library), candidates))
    return [
        (photo, thumbnail)
        for photo, thumbnail in zip(candidates, thumbnails, strict=True)
        if thumbnail is not None
    ]


def _thumbnail(photo: OpenversePhoto, library: PhotoLibrary) -> str | None:
    if photo.thumbnail is None:
        return None
    downloaded = library.download(photo.thumbnail)
    if downloaded is None or not downloaded.data:
        return None
    mime_type = (downloaded.content_type or "image/jpeg").split(";")[0].strip()
    if not mime_type.startswith("image/"):
        return None
    return f"data:{mime_type};base64,{base64.b64encode(downloaded.data).decode('ascii')}"


def _pick(
    frame: FilmFrame,
    candidates_with_thumbnails: Sequence[tuple[OpenversePhoto, str]],
    tools: PictureFindingTools,
) -> PhotoPick | None:
    """The picking model's choice, or ``None`` when there is nothing to pick from or its answer
    can't be used (then the frame falls back to an AI picture)."""
    if not candidates_with_thumbnails:
        return None
    thumbnails = [thumbnail for _, thumbnail in candidates_with_thumbnails]
    try:
        pick = tools.chooser.pick_photo(frame, thumbnails)
    except LLMCallError as model_error:
        logger.error("frame %d's photo pick: %s", frame.number, model_error.error_detail())
        return None
    if not 1 <= pick.best_photo_number <= len(thumbnails):
        logger.warning(
            "frame %d: picked photo %d of %d", frame.number, pick.best_photo_number, len(thumbnails)
        )
        return None
    return pick


def _closest_first(
    ranked: Sequence[OpenversePhoto], pick: PhotoPick | None
) -> list[OpenversePhoto]:
    """The candidates, the picking model's best one first."""
    if pick is None:
        return list(ranked)
    best = ranked[pick.best_photo_number - 1]
    return [best, *[photo for photo in ranked if photo is not best]]


# --- saving a picture -----------------------------------------------------------------------


def _save_photo(
    frame: FilmFrame,
    photo: OpenversePhoto,
    kind: PictureKind,
    pick: PhotoPick | None,
    phrases: list[str],
    folder: VideoWorkingFolder,
    tools: PictureFindingTools,
) -> FramePicture | None:
    """Download a real photo, check and save it; ``None`` when it can't be used."""
    if photo.url is None:
        return None
    for _ in range(PHOTO_DOWNLOAD_TRIES):
        downloaded = tools.library.download(photo.url)
        if downloaded is None:
            continue
        file_name = save_checked_picture(downloaded.data, frame.number, folder, tools.probe)
        if file_name is None:
            return None  # it downloaded but isn't a usable picture: fetching it again won't help
        return _save_choice(
            folder,
            FramePicture(
                frame_number=frame.number,
                file_name=file_name,
                kind=kind,
                focal_x=pick.focal_x if pick else CENTRE,
                focal_y=pick.focal_y if pick else CENTRE,
                credit=_credit(photo),
                ai_model=None,
                search_phrases=phrases,
            ),
        )
    return None


def _credit(photo: OpenversePhoto) -> PhotoCredit:
    return PhotoCredit(
        title=photo.title,
        creator=photo.creator,
        creator_url=photo.creator_url,
        license=photo.license,
        license_version=photo.license_version,
        license_url=photo.license_url,
        source_page=photo.foreign_landing_url,
        openverse_id=photo.id,
    )


def ai_picture_prompt(frame: FilmFrame) -> str:
    return (
        f"{AI_PICTURE_STYLE}\n\n"
        f'Show a real-world moment that fits this line of narration: "{frame.voiceover.strip()}"\n'
        f"The video's notes describe the frame as: {frame.scene.strip()} "
        "Show the real subject, not a graphic, map or diagram."
    )


def _save_ai_picture(
    frame: FilmFrame,
    phrases: list[str],
    folder: VideoWorkingFolder,
    tools: PictureFindingTools,
    trace: RunSpan,
    try_number: int,
) -> FramePicture | None:
    """One try at an AI picture, traced by hand; ``None`` when it failed or isn't usable."""
    prompt = ai_picture_prompt(frame)
    with trace.stage(
        "ai-picture",
        "span",
        input={"frame": frame.number, "try": try_number, "prompt": prompt},
        metadata={"model": tools.ai_picture_model},
    ) as span:
        try:
            picture = tools.picture_maker.make_picture(prompt, tools.ai_picture_model)
        except MediaCallError as media_error:
            logger.error("frame %d's AI picture, try %d: %s", frame.number, try_number, media_error)
            span.mark_error(f"{media_error.kind} ({media_error.status})")
            return None
        span.set_output({"mime_type": picture.mime_type, "cost_usd": picture.cost_usd})
        file_name = save_checked_picture(picture.data, frame.number, folder, tools.probe)
        if file_name is None:
            span.mark_error("the picture didn't pass its check")
            return None
    return _save_choice(
        folder,
        FramePicture(
            frame_number=frame.number,
            file_name=file_name,
            kind="ai",
            focal_x=CENTRE,
            focal_y=CENTRE,
            credit=None,
            ai_model=tools.ai_picture_model,
            search_phrases=phrases,
        ),
    )


def save_checked_picture(
    data: bytes,
    frame_number: int,
    folder: VideoWorkingFolder,
    probe: Callable[[Path], ProbedMedia | None],
) -> str | None:
    """Check a downloaded or made picture and save it as ``frame-NN.<jpg|png|webp>``.

    It is written under a temporary name and checked there; a picture that fails its check is
    thrown away. Returns the saved file's name, or ``None``."""
    unchecked = partial_path_for(folder.picture_path(frame_number, "unchecked"))
    save_bytes_in_one_piece(unchecked, data)  # FFprobe tells the kind from the content
    probed = probe(unchecked)
    problem = picture_problem(probed)
    extension = picture_extension(probed) if probed is not None else None
    if problem is not None or extension is None:
        logger.warning("frame %d's picture %s; thrown away", frame_number, problem)
        unchecked.unlink(missing_ok=True)
        return None
    for old_extension in PICTURE_EXTENSION_BY_CODEC.values():  # an earlier, rejected picture
        folder.picture_path(frame_number, old_extension).unlink(missing_ok=True)
    saved = folder.picture_path(frame_number, extension)
    move_into_place(unchecked, saved)
    return saved.name


def _save_choice(folder: VideoWorkingFolder, picture: FramePicture) -> FramePicture:
    """Save the frame's choice next to its picture: from now on the frame counts as found."""
    save_text_in_one_piece(
        folder.picture_choice_path(picture.frame_number), picture.model_dump_json(indent=2)
    )
    return picture
