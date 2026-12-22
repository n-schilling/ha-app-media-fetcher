"""Converting an uploaded file. ffmpeg and ffprobe are stand-ins here;
tests/apparmor.sh converts with the real ones."""

import asyncio
import json
from pathlib import Path
import sys

import pytest

from conftest import TOKEN, bearer, create_app, wait_for
from media_fetcher import api, convert
from media_fetcher.convert import Media, parse_probe, stream_args, tag_args
from media_fetcher.fetcher import FetchError

AUDIO = {
    "format": {"duration": "61.5", "tags": {"TITLE": "In the file"}},
    "streams": [
        {"codec_type": "video", "codec_name": "mjpeg", "disposition": {"attached_pic": 1}},
        {"codec_type": "audio", "codec_name": "pcm_s16le"},
    ],
}
MEDIA = b"\x00\x01RIFF" * 50


class Tools:
    """Writes ffmpeg and ffprobe as scripts that note how they were called."""

    def __init__(self, folder: Path, monkeypatch) -> None:
        self.folder = folder
        self.monkeypatch = monkeypatch
        self.log = folder / "calls"
        self.ffprobe(json.dumps(AUDIO))
        self.ffmpeg()

    def _write(self, name: str, body: str) -> None:
        path = self.folder / name
        path.write_text(
            f"#!{sys.executable}\nimport json, os, sys, time\n"
            f"open({str(self.log)!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n{body}\n"
        )
        path.chmod(0o755)
        self.monkeypatch.setattr(convert, name.upper(), str(path))

    def ffprobe(self, output: str, code: int = 0, errors: str = "") -> None:
        self._write("ffprobe", f"print({output!r}); sys.stderr.write({errors!r}); sys.exit({code})")

    def ffmpeg(self, body: str = "open(sys.argv[-1], 'wb').write(b'new' * 100)") -> None:
        self._write("ffmpeg", body)

    def calls(self) -> list[list[str]]:
        return [json.loads(line) for line in self.log.read_text().splitlines()]


@pytest.fixture
def tools(tmp_path, monkeypatch):
    folder = tmp_path / "tools"
    folder.mkdir()
    return Tools(folder, monkeypatch)


async def upload(client, query="kind=audio&format=mp3", data=MEDIA):
    return await client.post(f"/api/v1/files?{query}", data=data, headers=bearer())


async def run(client, manager, state, query="kind=audio&format=mp3", data=MEDIA) -> dict:
    """Uploads and waits until the job is in this state."""
    resp = await upload(client, query, data)
    created = await resp.json()
    assert resp.status == 201 and created["state"] == "queued"
    return await asyncio.to_thread(wait_for, manager, created["id"], state)


async def failed(client, manager, query="kind=audio&format=mp3", data=MEDIA) -> dict:
    return (await run(client, manager, "failed", query, data))["error"]


def test_what_ffprobe_tells():
    assert parse_probe(json.dumps(AUDIO)) == Media("In the file", 61.5, None, ("pcm_s16le",))
    assert parse_probe("{}") == Media(None, None, None, ())
    odd = {"format": {"duration": "N/A", "tags": {"title": " "}}}
    assert parse_probe(json.dumps(odd)) == Media(None, None, None, ())


@pytest.mark.parametrize(
    ("audio", "fmt", "codec"),
    [
        ("aac", "m4a", "copy"),
        ("mp3", "mp3", "copy"),
        ("opus", "opus", "copy"),
        ("flac", "wav", "pcm_s16le"),
        ("mp3", "m4a", "aac"),
        ("aac", "mp3", "libmp3lame"),
        ("vorbis", "opus", "libopus"),
        ("alac", "flac", "flac"),
    ],
)
def test_audio_is_copied_when_it_fits_else_encoded(audio, fmt, codec):
    args = stream_args(Media(None, 1, "h264", (audio, "ac3")), "audio", fmt)
    assert args[:4] == ["-map", "0:a:0", "-c:a", codec]


def test_ogg_keeps_its_tags_with_the_audio():
    stream = {"codec_type": "audio", "codec_name": "vorbis", "tags": {"TITLE": "Song"}}
    media = parse_probe(json.dumps({"format": {"format_name": "ogg"}, "streams": [stream]}))
    assert media.title == "Song" and media.stream_tags
    assert tag_args(media, "mp3", None) == ["-map_metadata:g", "0:s:a:0"]
    # In other containers a stream's title is the track's name
    found = {"format": {"format_name": "matroska,webm"}, "streams": [stream]}
    media = parse_probe(json.dumps(found))
    assert media.title is None and not media.stream_tags
    args = tag_args(media, "opus", "New")
    assert args == ["-map_metadata:g", "0:g", "-map_metadata:s:a", "-1", "-metadata", "title=New"]


def test_opus_gets_a_channel_layout_it_can_encode():
    args = stream_args(Media(None, 1, "h264", ("ac3",)), "audio", "opus")
    layouts = args[args.index("-af") + 1].partition("=channel_layouts=")[2].split("|")
    assert "5.1" in layouts and "5.1(side)" not in layouts
    assert "-af" not in stream_args(Media(None, 1, None, ("opus",)), "audio", "opus")


def test_video_takes_the_subtitles_its_container_holds():
    codecs = ("hdmv_pgs_subtitle", "subrip", "dvb_teletext", "mov_text")
    media = Media(None, 1, "h264", ("aac",), codecs)

    mp4 = " ".join(stream_args(media, "video", "mp4"))
    assert " -map 0:s:1 -c:s:0 mov_text -map 0:s:3 -c:s:1 mov_text -movflags" in mp4
    assert "0:s:0" not in mp4 and "0:s:2" not in mp4  # pictures, and what nothing holds
    mkv = " ".join(stream_args(media, "video", "mkv"))
    assert mkv.endswith(" -map 0:s:0 -c:s:0 copy -map 0:s:1 -c:s:1 copy -map 0:s:3 -c:s:2 srt")


def test_video_changes_its_container_only():
    args = stream_args(Media(None, 1, "h264", ("aac",)), "video", "mp4")
    assert args[args.index("-c") + 1] == "copy" and "-c:a" not in args and "-tag:v" not in args
    # Audio an mp4 cannot hold becomes AAC, HEVC gets the tag Apple's players need
    args = stream_args(Media(None, 1, "hevc", ("pcm_s16le",)), "video", "mp4")
    assert args[args.index("-c:a") + 1] == "aac" and args[args.index("-tag:v") + 1] == "hvc1"
    assert "-c:a" not in stream_args(Media(None, 1, "wmv3", ("wmav2",)), "video", "mkv")
    with pytest.raises(FetchError, match="wmv3 video does not fit into mp4") as err:
        stream_args(Media(None, 1, "wmv3", ()), "video", "mp4")
    assert err.value.code == "unsupported_file"


@pytest.mark.parametrize(
    ("media", "kind", "fmt"),
    [
        (Media(None, 1, "h264", ()), "audio", "mp3"),
        (Media(None, 1, None, ("mp3",)), "video", "mkv"),
    ],
)
def test_a_file_without_the_wanted_stream(media, kind, fmt):
    with pytest.raises(FetchError, match=f"the file has no {kind}") as err:
        stream_args(media, kind, fmt)
    assert err.value.code == "unsupported_file"


async def test_an_uploaded_file_is_converted(client, manager, tools):
    job = await run(client, manager, "done", "kind=audio&format=mp3&title=Good%20%0Anight")
    assert (job["source"], job["url"], job["title"], job["duration"]) == (
        "file",
        None,
        "Good night",
        62,
    )
    assert job["content_type"] == "audio/mpeg" and job["size"] == 300
    resp = await client.get(f"/api/v1/jobs/{job['id']}/file", headers=bearer())
    assert resp.status == 200 and await resp.read() == b"new" * 100
    # The upload itself is gone, only the result stays
    assert [p.name for p in (manager.root / job["id"]).iterdir()] == [f"{job['id']}.mp3"]
    probe, ffmpeg = tools.calls()
    for call in (probe, ffmpeg):
        assert call[call.index("-protocol_whitelist") + 1] == "file"
        allowed = call[call.index("-format_whitelist") + 1].split(",")
        assert not {"concat", "hls", "dash", "image2", "lavfi", "sdp"} & set(allowed)
        # The whitelists count for the input: they stand before it
        assert call.index("-format_whitelist") < call.index("-i")
    assert "title=Good night" in ffmpeg


async def test_without_a_title_the_files_own_stays(client, manager, tools):
    job = await run(client, manager, "done")
    assert job["title"] == "In the file"
    assert "-metadata" not in tools.calls()[1]


@pytest.mark.parametrize(
    "query",
    [
        "",
        "kind=picture",
        "kind=audio&format=mp4",
        "kind=audio&format=best",
        "kind=video&format=webm",
        "kind=audio&max_duration=0",
        "kind=audio&max_duration=-5",
        "kind=audio&max_duration=long",
    ],
)
async def test_wrong_queries(client, manager, query):
    resp = await upload(client, query)
    assert resp.status == 400 and (await resp.json())["error"]["code"] == "invalid_request"
    assert manager.snapshots() == []


async def test_an_upload_needs_the_token(client, manager):
    resp = await client.post("/api/v1/files?kind=audio", data=MEDIA)
    assert resp.status == 401 and manager.snapshots() == []


async def test_an_empty_or_too_large_upload_leaves_nothing(client, manager):
    resp = await upload(client, data=b"")
    assert resp.status == 400 and (await resp.json())["error"]["code"] == "empty_file"
    manager.fetcher.max_size = 1000

    async def chunks():
        for _ in range(4):
            yield b"x" * 400

    for data in (b"x" * 1001, chunks()):  # with its length told, and without
        resp = await upload(client, data=data)
        assert resp.status == 413 and (await resp.json())["error"]["code"] == "too_large"
    assert manager.snapshots() == [] and list(manager.root.iterdir()) == []


async def test_an_upload_needs_room(client, manager):
    manager.fetcher._free_space = lambda path: 1024**3 + 100
    resp = await upload(client, data=b"x" * 200)
    assert resp.status == 507 and (await resp.json())["error"]["code"] == "insufficient_storage"
    assert manager.snapshots() == []


async def test_room_that_runs_out_ends_the_upload(client, manager, monkeypatch):
    monkeypatch.setattr(api, "SPACE_CHECK_EVERY", 100)
    free = iter([1024**4, 0])
    manager.fetcher._free_space = lambda path: next(free)
    resp = await upload(client)
    assert resp.status == 507 and list(manager.root.iterdir()) == []


async def test_a_stalled_upload_gives_its_place_back(client, manager, monkeypatch):
    monkeypatch.setattr(api, "STALL_SECONDS", 0.05)

    async def stalls():
        yield b"x"
        await asyncio.sleep(0.5)

    resp = await upload(client, data=stalls())
    assert resp.status == 408 and (await resp.json())["error"]["code"] == "stalled"
    assert manager.snapshots() == [] and list(manager.root.iterdir()) == []


async def test_uploads_count_as_jobs_and_can_be_deleted(client, manager, tools):
    gates = [asyncio.Event(), asyncio.Event()]

    async def slow(gate):
        yield b"x" * 10
        await gate.wait()
        yield b"y" * 10

    uploads = [asyncio.create_task(upload(client, data=slow(gate))) for gate in gates]
    while [job["done_bytes"] for job in manager.snapshots()] != [10, 10]:
        await asyncio.sleep(0.01)
    assert {job["state"] for job in manager.snapshots()} == {"uploading"}
    assert (await upload(client)).status == 429
    first = manager.snapshots()[0]["id"]
    assert (await client.delete(f"/api/v1/jobs/{first}", headers=bearer())).status == 204
    for gate in gates:
        gate.set()
    answers = sorted([resp.status for resp in await asyncio.gather(*uploads)])
    assert answers == [201, 409] and manager.snapshot(first) is None


async def test_a_client_that_goes_away_leaves_nothing(client, manager):
    async def breaks():
        yield b"x" * 10
        await asyncio.sleep(30)

    task = asyncio.create_task(upload(client, data=breaks()))
    while not manager.snapshots():
        await asyncio.sleep(0.01)
    task.cancel()
    for _ in range(200):
        if not manager.snapshots() and not list(manager.root.iterdir()):
            return
        await asyncio.sleep(0.01)
    raise AssertionError(manager.snapshots())


async def test_what_is_no_media_file(client, manager, tools):
    tools.ffprobe("{}", code=1, errors="noise\nsource: Invalid data found\n")
    error = await failed(client, manager)
    assert error["code"] == "unsupported_file" and "Invalid data found" in error["message"]


@pytest.mark.parametrize("wait", ["", "sys.stdout.flush(); time.sleep(60)"])
async def test_tags_of_any_size_are_not_read(client, manager, tools, wait):
    """Neither from a program that has ended nor from one still writing."""
    tools._write("ffprobe", f"print('x' * 1_000_001); {wait}")
    error = await failed(client, manager)
    assert error == {"code": "unsupported_file", "message": "the file's tags are too large"}


async def test_a_title_from_the_file_is_one_short_line(client, manager, tools):
    tags = {"title": "A\n\x00 long " + "title " * 1000}
    tools.ffprobe(json.dumps({**AUDIO, "format": {"tags": tags}}))
    job = await run(client, manager, "done")
    assert job["title"].startswith("A long title title") and len(job["title"]) == 200


async def test_a_conversion_that_fails(client, manager, tools):
    tools.ffmpeg("sys.stderr.write('Conversion failed!'); sys.exit(1)")
    assert await failed(client, manager) == {
        "code": "convert_failed",
        "message": "Conversion failed!",
    }
    assert list(manager.root.iterdir()) == []
    tools.ffmpeg("pass")  # ends well, but left no file
    assert (await failed(client, manager))["code"] == "convert_failed"


async def test_the_length_and_the_size_have_limits(client, manager, tools):
    error = await failed(client, manager, "kind=audio&max_duration=60")
    assert error["code"] == "too_long" and "61 s" in error["message"]
    tools.ffprobe(json.dumps({**AUDIO, "format": {}}))
    assert (await failed(client, manager, "kind=audio&max_duration=60"))["code"] == "too_long"
    manager.fetcher.max_size = 500
    tools.ffmpeg("open(sys.argv[-1], 'wb').write(b'x' * 501)")
    assert (await failed(client, manager, data=b"x" * 400))["code"] == "too_large"


async def test_a_conversion_ends_at_once_when_deleted(client, manager, tools):
    tools.ffmpeg("sys.stderr.write('x\\n' * 200000); time.sleep(60)")
    job_id = (await run(client, manager, "converting"))["id"]
    assert (await client.delete(f"/api/v1/jobs/{job_id}", headers=bearer())).status == 204
    assert await asyncio.to_thread(wait_for, manager, job_id, None) is None


async def test_a_conversion_that_stalls_or_fills_the_disk_ends(client, manager, tools, monkeypatch):
    tools.ffmpeg("time.sleep(60)")
    monkeypatch.setattr(convert, "CONVERT_SECONDS", 0.3)
    error = await failed(client, manager)
    assert error["code"] == "convert_failed" and "took longer" in error["message"]
    monkeypatch.setattr(convert, "CONVERT_SECONDS", 60)
    sizes = [1024**4]
    manager.fetcher._free_space = lambda path: sizes[0]
    job_id = (await run(client, manager, "converting"))["id"]
    sizes[0] = 0
    job = await asyncio.to_thread(wait_for, manager, job_id, "failed")
    assert job["error"]["code"] == "insufficient_storage"


async def test_the_page_uploads_through_the_ingress_only(client, manager, aiohttp_client, tools):
    page = await (await client.get("/")).text()
    form = page[page.index('<form id="convert">') :]
    form = form[: form.index("</form>")]
    assert 'type="file"' in form and "audio/wav" in form and "best" not in form
    headers = {"X-Requested-With": "media-fetcher"}
    assert (await client.post("/files?kind=audio", data=MEDIA)).status == 400
    resp = await client.post("/files?kind=audio&format=wav", data=MEDIA, headers=headers)
    assert resp.status == 201
    await asyncio.to_thread(wait_for, manager, (await resp.json())["id"], "done")
    for lang, text in (("en", "uploaded file"), ("de", "hochgeladene Datei")):
        page = await (await client.get("/", headers={"Cookie": f"ha_lang={lang}"})).text()
        assert text in page
    other = await aiohttp_client(create_app(manager, TOKEN, {}, "1.0.0"))
    resp = await other.post("/files?kind=audio", data=MEDIA, headers=headers)
    assert resp.status == 403 and (await resp.json())["error"]["code"] == "forbidden"
