"""Converts a file a client uploaded, with ffmpeg.

The file can be anything, so ffmpeg reads it with care: only as one of the
containers in CONTAINERS, none of which names other files to open (a playlist
or a concat list does), only through the file protocol, and in the app under
the AppArmor profile without network that sees the jobs' files alone.

Audio takes the first audio stream, of a video too, and copies it when it
already has the wanted codec. Video changes its container only, and takes its
audio and the subtitles the new one can hold along: encoding video anew would
keep a small computer busy for hours.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time

from .fetcher import MB, FetchError, Report, check_duration, clean_message
from .ytdlp import DownloadCancelled

FFMPEG = "ffmpeg"
FFPROBE = "ffprobe"
SOURCE = "source"  # the uploaded file's name in the job's folder
# ffmpeg's demuxers a file may be read with
CONTAINERS = (
    "aac,ac3,aiff,amr,ape,asf,avi,caf,eac3,flac,flv,matroska,mov,mp3,mpeg,mpegts,ogg,w64,wav,wv"
)
INPUT_ARGS = ("-protocol_whitelist", "file", "-format_whitelist", CONTAINERS, "-i", SOURCE)
AAC = ("aac", "-b:a", "192k")
# What libopus encodes; it refuses others, such as the 5.1(side) of most films,
# instead of taking the nearest one
OPUS_LAYOUTS = "mono|stereo|3.0|quad|5.0|5.1|6.1|7.1"
# Each audio format: the codec that is copied, and how others are encoded
AUDIO = {
    "m4a": ("aac", AAC),
    "mp3": ("mp3", ("libmp3lame", "-q:a", "2")),
    "opus": ("opus", ("libopus", "-b:a", "128k", "-af", f"aformat=channel_layouts={OPUS_LAYOUTS}")),
    "flac": ("flac", ("flac",)),
    "wav": ("pcm_s16le", ("pcm_s16le",)),
}
KINDS = {"audio": tuple(AUDIO), "video": ("mp4", "mkv")}
# What players find in an mp4; other audio becomes AAC, other video is refused
MP4_VIDEO = frozenset({"h264", "hevc", "av1", "vp9", "mpeg4", "mpeg2video", "mpeg1video"})
MP4_AUDIO = frozenset({"aac", "mp3", "ac3", "eac3", "alac", "flac", "opus"})
# Subtitles as text become what the container holds; pictures fit into mkv only
TEXT_SUBTITLES = frozenset({"subrip", "ass", "ssa", "webvtt", "mov_text", "text"})
PICTURE_SUBTITLES = frozenset({"hdmv_pgs_subtitle", "dvd_subtitle", "dvb_subtitle"})
PROBE_SECONDS = 60
# The longest a conversion may take, so a file made to stall ends as well
CONVERT_SECONDS = 60 * 60
LOOK_EVERY = 0.2  # seconds between looks at a running program
OUTPUT_LENGTH = MB  # of what ffprobe tells; a file can bring a title of any size
ERROR_LINES = 5  # of what ffmpeg says, the last ones are kept


@dataclass(frozen=True)
class Media:
    """What ffprobe tells about a file."""

    title: str | None
    duration: float | None
    video: str | None  # the first video stream's codec, a cover picture aside
    audio: tuple[str, ...]  # the audio streams' codecs
    subtitles: tuple[str, ...] = ()  # the subtitle streams' codecs
    stream_tags: bool = False  # Ogg: the tags belong to the audio, not to the file


def _run(
    command: list[str], directory: Path, seconds: float, look: Callable[[], None]
) -> tuple[int, str, list[str]]:
    """Runs a program in directory: exit code, output, last lines of its
    errors. look runs again and again and ends the program by raising."""

    def check_output() -> None:
        if os.fstat(output.fileno()).st_size > OUTPUT_LENGTH:
            raise FetchError("unsupported_file", "the file's tags are too large")

    tail: deque[str] = deque(maxlen=ERROR_LINES)
    with tempfile.TemporaryFile() as output:
        process = subprocess.Popen(
            command,
            cwd=directory,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
        )
        errors = process.stderr
        assert errors is not None
        # Read all the time: a broken file has a lot to say, and a full pipe
        # would stop the program
        reader = threading.Thread(target=lambda: tail.extend(errors), daemon=True)
        reader.start()
        try:
            end = time.monotonic() + seconds
            while True:
                try:
                    code = process.wait(LOOK_EVERY)
                    break
                except subprocess.TimeoutExpired:
                    look()
                    check_output()
                    if time.monotonic() > end:
                        raise FetchError(
                            "convert_failed", f"{command[0]} took longer than {seconds:.0f} s"
                        ) from None
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            reader.join(5)
            errors.close()
        check_output()
        output.seek(0)
        return code, output.read().decode(errors="replace"), list(tail)


def _number(value: object) -> float | None:
    try:
        return float(value) if isinstance(value, (str, int, float)) else None
    except ValueError:
        return None


def parse_probe(text: str) -> Media:
    """ffprobe's JSON."""
    data = json.loads(text)
    found = data.get("format") or {}
    streams = data.get("streams") or []
    sound = [stream for stream in streams if stream.get("codec_type") == "audio"]
    # Elsewhere a stream's title names the track ("Stereo", "Commentary")
    stream_tags = found.get("format_name") == "ogg" and bool(sound)
    tagged = sound[0] if stream_tags else found
    tags = {str(key).lower(): value for key, value in (tagged.get("tags") or {}).items()}
    title = tags.get("title")
    video = [
        str(stream.get("codec_name"))
        for stream in streams
        if stream.get("codec_type") == "video"
        and not (stream.get("disposition") or {}).get("attached_pic")
    ]
    return Media(
        title=title if isinstance(title, str) and title.strip() else None,
        duration=_number(found.get("duration")),
        video=video[0] if video else None,
        audio=tuple(str(stream.get("codec_name")) for stream in sound),
        subtitles=tuple(
            str(s.get("codec_name")) for s in streams if s.get("codec_type") == "subtitle"
        ),
        stream_tags=stream_tags,
    )


def probe(directory: Path, look: Callable[[], None]) -> Media:
    # Of the tags the title only, however the file writes it
    title = "title,TITLE,Title"
    entries = (
        f"format=duration,format_name:format_tags={title}"
        f":stream=codec_type,codec_name:stream_disposition=attached_pic:stream_tags={title}"
    )
    command = [FFPROBE, "-v", "error", "-of", "json", "-show_entries", entries, *INPUT_ARGS]
    code, output, errors = _run(command, directory, PROBE_SECONDS, look)
    if code:
        raise FetchError(
            "unsupported_file", clean_message(f"no audio or video file: {_last(errors)}")
        )
    return parse_probe(output)


def _last(errors: list[str]) -> str:
    lines = [line.strip() for line in errors if line.strip()]
    return lines[-1].removeprefix(f"{SOURCE}: ") if lines else "no reason given"


def subtitle_args(codecs: tuple[str, ...], fmt: str) -> list[str]:
    """The subtitles the container can hold."""
    args: list[str] = []
    taken = 0
    for index, codec in enumerate(codecs):
        if codec in TEXT_SUBTITLES:
            # mkv holds all of them as they are, but not mp4's own
            encoder = "mov_text" if fmt == "mp4" else "srt" if codec == "mov_text" else "copy"
        elif codec in PICTURE_SUBTITLES and fmt == "mkv":
            encoder = "copy"
        else:
            continue
        args += ["-map", f"0:s:{index}", f"-c:s:{taken}", encoder]
        taken += 1
    return args


def tag_args(media: Media, fmt: str, title: str | None) -> list[str]:
    """The file's tags, and the title in place of its own."""
    args = ["-map_metadata:g", "0:s:a:0" if media.stream_tags else "0:g"]
    if fmt == "opus":
        # Its tags belong to the stream, where a track's name would win
        args += ["-map_metadata:s:a", "-1"]
    if title:
        args += ["-metadata", f"title={title}"]
    return args


def stream_args(media: Media, kind: str, fmt: str) -> list[str]:
    """The streams taken from the file and how; FetchError when it has none
    that fit."""
    if kind == "audio":
        if not media.audio:
            raise FetchError("unsupported_file", "the file has no audio")
        codec, encoder = AUDIO[fmt]
        args = ["-map", "0:a:0", "-c:a", *(["copy"] if media.audio[0] == codec else encoder)]
    else:
        if not media.video:
            raise FetchError("unsupported_file", "the file has no video")
        args = ["-map", "0:V:0", "-map", "0:a?", "-c", "copy"]
        if fmt == "mp4":
            if media.video not in MP4_VIDEO:
                raise FetchError(
                    "unsupported_file",
                    f"{media.video} video does not fit into mp4 and is not encoded anew; try mkv",
                )
            if any(codec not in MP4_AUDIO for codec in media.audio):
                args += ["-c:a", *AAC]
            if media.video == "hevc":
                args += ["-tag:v", "hvc1"]  # the tag Apple's players need
        args += subtitle_args(media.subtitles, fmt)
    if fmt in ("m4a", "mp4"):
        args += ["-movflags", "+faststart"]
    return args


def convert(
    directory: Path,
    job_id: str,
    kind: str,
    fmt: str,
    title: str | None,
    max_duration: int | None,
    report: Report,
    *,
    max_size: int | None,
    space_left: Callable[[Path], bool],
) -> Path:
    """Converts directory/SOURCE; returns the new file. The title, when
    given, replaces the one in the file. Raises FetchError, or
    DownloadCancelled when the job was cancelled."""

    def look() -> None:
        if report.is_cancelled():
            raise DownloadCancelled("cancelled")
        if not space_left(directory):
            raise FetchError("insufficient_storage", "the data partition is nearly full")

    media = probe(directory, look)
    report.probed({"title": title or media.title, "duration": media.duration})
    check_duration(media.duration, max_duration, "the file does not tell its length")
    streams = stream_args(media, kind, fmt)
    look()
    report.set_state("converting")
    target = directory / f"{job_id}.{fmt}"
    command = [FFMPEG, "-nostdin", "-hide_banner", "-loglevel", "error", *INPUT_ARGS, *streams]
    command += tag_args(media, fmt, title)
    if max_size is not None:
        # ffmpeg stops once it has written this much: past the limit, so the
        # check below tells a cut file from a whole one
        command += ["-fs", str(max_size + MB)]
    command += ["-y", target.name]
    code, _, errors = _run(command, directory, CONVERT_SECONDS, look)
    if code or not target.is_file() or not target.stat().st_size:
        raise FetchError("convert_failed", clean_message(_last(errors)))
    if max_size is not None and target.stat().st_size > max_size:
        raise FetchError("too_large", f"larger than the limit of {max_size // MB} MB")
    (directory / SOURCE).unlink(missing_ok=True)
    return target
