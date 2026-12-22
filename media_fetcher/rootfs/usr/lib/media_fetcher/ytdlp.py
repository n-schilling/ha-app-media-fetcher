"""yt-dlp, typed: the one module that imports it.

yt-dlp ships no type information (no py.typed, no stubs), so mypy sees all it
exports as Any (mypy.ini, section [mypy-yt_dlp.*]). This module gives the parts
the service uses a type of their own, and the rest of the code imports yt-dlp
only from here: what is untyped stays in this file.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
import inspect
from typing import Protocol

import yt_dlp
from yt_dlp.downloader.external import FFmpegFD
import yt_dlp.postprocessor
from yt_dlp.postprocessor import FFmpegPostProcessor
import yt_dlp.utils

# What yt-dlp extracted about a link; its keys depend on the site, so every
# value is checked where it is read
type Info = dict[str, object]
# The options YoutubeDL takes, and what its hooks receive
type Options = dict[str, object]

DownloadCancelled: type[Exception] = yt_dlp.utils.DownloadCancelled
DownloadError: type[Exception] = yt_dlp.utils.DownloadError
VERSION: str = yt_dlp.version.__version__


class JsRuntimeInfo(Protocol):
    @property
    def name(self) -> str: ...
    @property
    def version(self) -> str: ...
    @property
    def supported(self) -> bool: ...


class JsRuntime(Protocol):
    @property
    def info(self) -> JsRuntimeInfo | None: ...


class YoutubeDL(Protocol):
    """The part of yt_dlp.YoutubeDL the service uses."""

    @property
    def _js_runtimes(self) -> Mapping[str, JsRuntime]: ...
    def __enter__(self) -> YoutubeDL: ...
    def __exit__(self, *args: object) -> None: ...
    def extract_info(self, url: str, download: bool = True) -> Info | None: ...
    def process_ie_result(self, ie_result: Info, download: bool = True) -> object: ...
    def sanitize_info(self, info_dict: Info, remove_private_keys: bool = False) -> Info: ...


type YoutubeDLClass = Callable[[Options], YoutubeDL]
YOUTUBE_DL: YoutubeDLClass = yt_dlp.YoutubeDL


class PostProcessor(Protocol):
    @classmethod
    def pp_key(cls) -> str: ...


_FFMPEG_POSTPROCESSOR: type[PostProcessor] = FFmpegPostProcessor
# The keys of yt-dlp's ffmpeg postprocessors, for their own arguments
# ("<key>+ffmpeg_i"): every subclass of FFmpegPostProcessor it has
FFMPEG_KEYS: list[str] = sorted(
    cls.pp_key().lower()
    for cls in vars(yt_dlp.postprocessor).values()
    if inspect.isclass(cls)
    and issubclass(cls, _FFMPEG_POSTPROCESSOR)
    and cls is not _FFMPEG_POSTPROCESSOR
)


def ffmpeg_version() -> str | None:
    """ffmpeg's version as yt-dlp finds it; None without ffmpeg."""
    found: object = FFmpegPostProcessor.get_versions().get("ffmpeg")
    return found if isinstance(found, str) and found else None


# FFmpegFD.real_download(self, filename, info_dict): yt-dlp's download through ffmpeg
type RealDownload = Callable[[object, str, Info], bool]
FFMPEG_DOWNLOAD: RealDownload = FFmpegFD.real_download


def replace_ffmpeg_download(replacement: RealDownload) -> None:
    """Puts replacement in the place of FFmpegFD.real_download."""
    if FFmpegFD.real_download is not replacement:
        FFmpegFD.real_download = replacement
