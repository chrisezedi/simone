"""Step 1, finding pictures (ADR 0036): one picture per frame, saved in the working folder.

For each frame that has no saved picture yet, in this order:
1. the picking model lists what the line names (people, organisations, places, events,
   products) and whether it is about now or the past;
2. named things first: when the line names something, its Commons photos (its Wikidata image,
   then files marked as depicting it, an organisation's logo as a last resort) that pass the
   licence and satire rules go to the picking model on their own, so a named person's real
   photo wins when it fits;
3. otherwise, or when none fits, the picking model writes a photo search and a broader one, and
   Openverse is searched without Flickr (the broader search when the first finds fewer than 5,
   then the first once more with Flickr when there are still fewer than 5);
4. at most 8 candidates, tall or large photos first, go to the picking model as thumbnails; it
   rejects watermarks, agency credits, satire, unnamed people and old photos on modern lines,
   and may say that none fits (a weak fit counts as none);
5. a photo that fits is downloaded (fetched again once if the first download fails) and checked;
6. otherwise an AI picture with no real people is made, tried twice, and marked as AI;
7. if both AI tries fail, the previous frame's picture is shown again (frame 1, which has none,
   gets the closest Openverse photo instead);
8. if there is no picture at all, the step fails for that frame.

Each picture is checked (it opens, is a JPEG, PNG or WebP, and is at least 600 px on its shorter
side) and saved in one piece, then its choice and credit (with its source, and the Wikidata id
for a Commons photo) are saved next to it. A retry reuses every frame already saved and finds
only the missing ones (ADR 0035). Each frame's search is traced: what the line names, the
Wikidata ids, how many candidates each source offered, why candidates were rejected, and which
source won.
"""

import base64
import logging
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Protocol

from pydantic import ValidationError

from simone.llm.errors import LLMCallError
from simone.tracing import JsonValue, RunSpan
from simone.video.film_frames import FilmFrame
from simone.video.frame_pictures import FramePicture, PhotoCredit, PhotoSource, PictureKind
from simone.video.frame_subjects import FrameSubjects
from simone.video.media_checks import (
    PICTURE_EXTENSION_BY_CODEC,
    ProbedMedia,
    picture_extension,
    picture_problem,
)
from simone.video.named_thing_photos import (
    CommonsCandidate,
    NamedThingLibrary,
    commons_photos_of,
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
    "labels, maps or logos anywhere in the picture. Never show a real, named person, and no "
    "face that could be taken for one: when the narration is about someone real, show the "
    "setting, objects or places instead, or people seen from behind or too far away to "
    "recognise."
)  # a made-up photo of a real person could mislead viewers, so AI pictures never show one


class PhotoLibrary(Protocol):
    """Openverse (``OpenverseClient``); tests pass a fake."""

    def search_photos(self, phrase: str, *, allow_flickr: bool = False) -> list[OpenversePhoto]: ...
    def download(self, url: str) -> DownloadedFile | None: ...


class PictureChooser(Protocol):
    """The picking model (``ModelPictureChooser``); tests pass a fake."""

    def name_frame_subjects(
        self, frame: FilmFrame, earlier_lines: Sequence[str]
    ) -> FrameSubjects: ...
    def write_photo_searches(self, frame: FilmFrame) -> PhotoSearches: ...
    def pick_photo(
        self, frame: FilmFrame, thumbnails: Sequence[str], subjects: FrameSubjects
    ) -> PhotoPick: ...


class PictureMaker(Protocol):
    """Makes AI pictures (``OpenRouterMediaClient``); tests pass a fake."""

    def make_picture(self, prompt: str, model: str) -> GeneratedPicture: ...


@dataclass(frozen=True)
class PictureFindingTools:
    library: PhotoLibrary  # Openverse
    commons: NamedThingLibrary  # Wikidata and Wikimedia Commons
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
    used for one frame isn't used again for another (unless shown again as a last resort)."""
    saved_pictures = {
        frame.number: saved_frame_picture(frame.number, folder, tools.probe) for frame in frames
    }
    used_photo_keys = {
        picture.credit.photo_key
        for picture in saved_pictures.values()
        if picture is not None and picture.credit is not None
    }
    pictures: list[FramePicture] = []
    earlier_lines: list[str] = []
    for frame in frames:
        picture = saved_pictures[frame.number]
        if picture is None:
            if should_stop():
                raise VideoStoppedError
            previous = pictures[-1] if pictures else None
            picture = find_picture_for_frame(
                frame, earlier_lines, previous, folder, tools, trace, used_photo_keys
            )
            if picture.credit is not None:
                used_photo_keys.add(picture.credit.photo_key)
        pictures.append(picture)
        earlier_lines.append(frame.voiceover)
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


# --- what one frame's search found, for the trace -------------------------------------------

FrameWinner = Literal["wikimedia", "openverse", "ai", "reused", "closest_photo"]


@dataclass(frozen=True)
class PhotoCandidate:
    """A real photo the picking model may choose, from Commons or Openverse."""

    picture_url: str  # downloaded when it is chosen
    thumbnail_url: str  # shown to the picking model
    credit: PhotoCredit

    @property
    def source(self) -> PhotoSource:
        return self.credit.source


@dataclass
class FramePictureSearch:
    """What a frame's search found, saved on its trace stage."""

    subjects: FrameSubjects
    qid_by_name: dict[str, str] = field(default_factory=dict)
    candidate_counts: dict[PhotoSource, int] = field(
        default_factory=lambda: {"wikimedia": 0, "openverse": 0}
    )
    rejected: list[str] = field(default_factory=list)
    won: FrameWinner | None = None

    def as_trace_output(self) -> JsonValue:
        return {
            "subjects": [
                {"name": subject.name, "kind": subject.kind} for subject in self.subjects.subjects
            ],
            "era": self.subjects.era,
            "wikidata_qids": dict(self.qid_by_name),
            "candidates": {source: count for source, count in self.candidate_counts.items()},
            "rejected": list(self.rejected),
            "won": self.won,
        }


def winner_of(picture: FramePicture) -> FrameWinner:
    if picture.kind == "photo" and picture.credit is not None:
        return picture.credit.source
    if picture.kind == "photo":
        return "openverse"
    return picture.kind


# --- one frame ------------------------------------------------------------------------------


def find_picture_for_frame(
    frame: FilmFrame,
    earlier_lines: Sequence[str],
    previous_picture: FramePicture | None,
    folder: VideoWorkingFolder,
    tools: PictureFindingTools,
    trace: RunSpan,
    used_photo_keys: set[str],
) -> FramePicture:
    """Find, check and save one frame's picture, in the order above, inside its own trace
    stage, never using a photo another frame already uses."""
    with trace.stage(
        f"frame {frame.number} picture",
        "span",
        input={"frame": frame.number, "voiceover": frame.voiceover},
    ) as span:
        search = FramePictureSearch(subjects=_name_subjects(frame, earlier_lines, tools))
        try:
            picture = _find_in_order(
                frame, previous_picture, search, folder, tools, trace, used_photo_keys
            )
        except VideoStepError as step_error:
            span.set_output(search.as_trace_output())
            span.mark_error(step_error.reason)
            raise
        search.won = winner_of(picture)
        span.set_output(search.as_trace_output())
    return picture


def _find_in_order(
    frame: FilmFrame,
    previous_picture: FramePicture | None,
    search: FramePictureSearch,
    folder: VideoWorkingFolder,
    tools: PictureFindingTools,
    trace: RunSpan,
    used_photo_keys: set[str],
) -> FramePicture:
    named_photo = _named_thing_photo(frame, search, folder, tools, used_photo_keys)
    if named_photo is not None:
        return named_photo

    searches = _write_searches(frame, tools)
    phrases = [searches.search_phrase, searches.broader_search_phrase]
    found = search_with_broadening(tools.library, searches, frame.number)
    unused = [photo for photo in found if photo.id not in used_photo_keys]
    candidates = [_openverse_candidate(photo) for photo in choose_candidates(unused)]
    offered, pick = _offer_to_the_picking_model(frame, candidates, search, tools)
    if pick is not None and not pick.none_fits:
        best = offered[pick.best_photo_number - 1]
        saved = _save_photo(frame, best, "photo", pick, phrases, folder, tools)
        if saved is not None:
            return saved

    for try_number in range(1, AI_PICTURE_TRIES + 1):
        saved = _save_ai_picture(frame, phrases, folder, tools, trace, try_number)
        if saved is not None:
            return saved

    if previous_picture is not None:
        reused = _reuse_previous_picture(frame, previous_picture, phrases, folder, tools)
        if reused is not None:
            return reused
    else:
        picked = _picked_candidate(offered, pick)
        for candidate in _closest_first(offered, pick):
            focal = pick if candidate is picked else None  # its focal point is for that photo
            saved = _save_photo(frame, candidate, "closest_photo", focal, phrases, folder, tools)
            if saved is not None:
                return saved
    raise VideoStepError("finding_pictures", f"Couldn't find a picture for frame {frame.number}")


def _name_subjects(
    frame: FilmFrame, earlier_lines: Sequence[str], tools: PictureFindingTools
) -> FrameSubjects:
    """What the line names; when the model doesn't answer, nothing (the frame then goes
    straight to the Openverse search, as before named things came first)."""
    try:
        return tools.chooser.name_frame_subjects(frame, earlier_lines)
    except LLMCallError as model_error:
        logger.error("frame %d's named subjects: %s", frame.number, model_error.error_detail())
        return FrameSubjects(subjects=[], era="modern")


def _named_thing_photo(
    frame: FilmFrame,
    search: FramePictureSearch,
    folder: VideoWorkingFolder,
    tools: PictureFindingTools,
    used_photo_keys: set[str],
) -> FramePicture | None:
    """A Commons photo of what the line names, when one passes the rules and fits. Commons
    candidates go to the picking model on their own, so a named person's real photo isn't
    beaten by a prettier stock photo."""
    if not search.subjects.subjects:
        return None
    found = commons_photos_of(search.subjects, tools.commons, used_photo_keys)
    search.qid_by_name = found.qid_by_name
    search.rejected.extend(found.rejected)
    candidates = [_commons_candidate(candidate) for candidate in found.candidates]
    offered, pick = _offer_to_the_picking_model(frame, candidates[:MAX_CANDIDATES], search, tools)
    if pick is None or pick.none_fits:
        return None
    names = [subject.name for subject in search.subjects.subjects]
    best = offered[pick.best_photo_number - 1]
    return _save_photo(frame, best, "photo", pick, names, folder, tools)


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
    """The first search's photos (without Flickr), plus a broader search's when it found fewer
    than 5; when that still makes fewer than 5, the first search once more with Flickr allowed.
    Flickr photos then face the same strict picking model as every other candidate."""
    photos = _search(library, searches.search_phrase, frame_number)
    broader = searches.broader_search_phrase
    if len(photos) < BROADER_SEARCH_BELOW and broader and broader != searches.search_phrase:
        photos += _new_photos(photos, _search(library, broader, frame_number))
    if len(photos) < BROADER_SEARCH_BELOW:
        with_flickr = _search(library, searches.search_phrase, frame_number, allow_flickr=True)
        photos += _new_photos(photos, with_flickr)
    return photos


def _new_photos(
    photos_so_far: Sequence[OpenversePhoto], more: Sequence[OpenversePhoto]
) -> list[OpenversePhoto]:
    seen = {photo.id for photo in photos_so_far}
    return [photo for photo in more if photo.id not in seen]


def _search(
    library: PhotoLibrary, phrase: str, frame_number: int, *, allow_flickr: bool = False
) -> list[OpenversePhoto]:
    try:
        return library.search_photos(phrase, allow_flickr=allow_flickr)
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


def _commons_candidate(candidate: CommonsCandidate) -> PhotoCandidate:
    file = candidate.file
    return PhotoCandidate(
        picture_url=file.picture_url,
        thumbnail_url=file.picture_url,
        credit=PhotoCredit(
            title=_commons_title(file.title),
            creator=file.artist,
            creator_url=None,
            license=file.licence_name,
            license_version=None,
            license_url=file.licence_url,
            source_page=file.page_url,
            source="wikimedia",
            commons_file=file.title,
            wikidata_qid=candidate.qid,
        ),
    )


def _commons_title(file_title: str) -> str:
    """ "File:Jensen Huang at Stanford.jpg" -> "Jensen Huang at Stanford"."""
    name = file_title.removeprefix("File:")
    stem, dot, _ = name.rpartition(".")
    return stem if dot else name


def _openverse_candidate(photo: OpenversePhoto) -> PhotoCandidate:
    return PhotoCandidate(
        picture_url=photo.url or "",
        thumbnail_url=photo.thumbnail or "",
        credit=PhotoCredit(
            title=photo.title,
            creator=photo.creator,
            creator_url=photo.creator_url,
            license=photo.license,
            license_version=photo.license_version,
            license_url=photo.license_url,
            source_page=photo.foreign_landing_url,
            source="openverse",
            openverse_id=photo.id,
        ),
    )


def _downloader(
    source: PhotoSource, tools: PictureFindingTools
) -> PhotoLibrary | NamedThingLibrary:
    return tools.commons if source == "wikimedia" else tools.library


def _offer_to_the_picking_model(
    frame: FilmFrame,
    candidates: Sequence[PhotoCandidate],
    search: FramePictureSearch,
    tools: PictureFindingTools,
) -> tuple[list[PhotoCandidate], PhotoPick | None]:
    """The candidates whose thumbnail downloaded, numbered from 1 as the picking model saw
    them, and its pick (``None`` when there was nothing to pick from or its answer can't be
    used). Its rejections are added to the frame's search record."""
    offered = _with_thumbnails(candidates, tools)
    if not offered:
        return [], None
    ranked = [candidate for candidate, _ in offered]
    source = ranked[0].source
    search.candidate_counts[source] += len(ranked)
    pick = _pick(frame, [thumbnail for _, thumbnail in offered], search.subjects, tools)
    if pick is not None:
        search.rejected.extend(
            f"{source} photo {rejection.photo_number}: {rejection.reason}"
            for rejection in pick.rejected_photos
        )
    return ranked, pick


def _with_thumbnails(
    candidates: Sequence[PhotoCandidate], tools: PictureFindingTools
) -> list[tuple[PhotoCandidate, str]]:
    """Each candidate whose thumbnail downloaded, with it as a data URL (the picking model is
    sent the pictures themselves, not links it would have to fetch)."""
    if not candidates:
        return []
    with ThreadPoolExecutor(max_workers=THUMBNAIL_DOWNLOADS_AT_ONCE) as pool:
        thumbnails = list(pool.map(lambda candidate: _thumbnail(candidate, tools), candidates))
    return [
        (candidate, thumbnail)
        for candidate, thumbnail in zip(candidates, thumbnails, strict=True)
        if thumbnail is not None
    ]


def _thumbnail(candidate: PhotoCandidate, tools: PictureFindingTools) -> str | None:
    if not candidate.thumbnail_url:
        return None
    downloaded = _downloader(candidate.source, tools).download(candidate.thumbnail_url)
    if downloaded is None or not downloaded.data:
        return None
    mime_type = (downloaded.content_type or "image/jpeg").split(";")[0].strip()
    if not mime_type.startswith("image/"):
        return None
    return f"data:{mime_type};base64,{base64.b64encode(downloaded.data).decode('ascii')}"


def _pick(
    frame: FilmFrame,
    thumbnails: Sequence[str],
    subjects: FrameSubjects,
    tools: PictureFindingTools,
) -> PhotoPick | None:
    """The picking model's choice, or ``None`` when its answer can't be used (then the frame
    falls back as if nothing fitted)."""
    try:
        pick = tools.chooser.pick_photo(frame, thumbnails, subjects)
    except LLMCallError as model_error:
        logger.error("frame %d's photo pick: %s", frame.number, model_error.error_detail())
        return None
    if not pick.none_fits and not 1 <= pick.best_photo_number <= len(thumbnails):
        logger.warning(
            "frame %d: picked photo %d of %d", frame.number, pick.best_photo_number, len(thumbnails)
        )
        return None
    return pick


def _picked_candidate(
    ranked: Sequence[PhotoCandidate], pick: PhotoPick | None
) -> PhotoCandidate | None:
    if pick is None or not 1 <= pick.best_photo_number <= len(ranked):
        return None
    return ranked[pick.best_photo_number - 1]


def _closest_first(
    ranked: Sequence[PhotoCandidate], pick: PhotoPick | None
) -> list[PhotoCandidate]:
    """The candidates the picking model didn't reject outright (for a watermark, satire, an
    unnamed person...), its least bad one first."""
    rejected_numbers = (
        {rejection.photo_number for rejection in pick.rejected_photos} if pick else set()
    )
    not_rejected = [
        candidate
        for number, candidate in enumerate(ranked, start=1)
        if number not in rejected_numbers
    ]
    best = _picked_candidate(ranked, pick)
    if best is None or best not in not_rejected:
        return not_rejected
    return [best, *[candidate for candidate in not_rejected if candidate is not best]]


# --- saving a picture -----------------------------------------------------------------------


def _save_photo(
    frame: FilmFrame,
    candidate: PhotoCandidate,
    kind: PictureKind,
    pick: PhotoPick | None,
    phrases: list[str],
    folder: VideoWorkingFolder,
    tools: PictureFindingTools,
) -> FramePicture | None:
    """Download a real photo, check and save it; ``None`` when it can't be used."""
    if not candidate.picture_url:
        return None
    for _ in range(PHOTO_DOWNLOAD_TRIES):
        downloaded = _downloader(candidate.source, tools).download(candidate.picture_url)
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
                credit=candidate.credit,
                ai_model=None,
                search_phrases=phrases,
            ),
        )
    return None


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


def _reuse_previous_picture(
    frame: FilmFrame,
    previous: FramePicture,
    phrases: list[str],
    folder: VideoWorkingFolder,
    tools: PictureFindingTools,
) -> FramePicture | None:
    """Show the previous frame's picture again (owner, 2026-12-04: better than a poor fit).
    It is copied to this frame's own file, so each frame still has its picture."""
    try:
        data = (folder.pictures_dir / previous.file_name).read_bytes()
    except OSError:
        return None
    file_name = save_checked_picture(data, frame.number, folder, tools.probe)
    if file_name is None:
        return None
    original_frame = previous.reused_from_frame or previous.frame_number
    return _save_choice(
        folder,
        previous.model_copy(
            update={
                "frame_number": frame.number,
                "file_name": file_name,
                "kind": "reused",
                "reused_from_frame": original_frame,
                "search_phrases": phrases,
            }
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
