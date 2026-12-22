"""Starting and stopping the service."""

import asyncio
import contextlib
import logging
import os
import signal
import socket
import time

import aiohttp
import pytest

from media_fetcher import __main__ as main


class Threads:
    """Stands in for the job manager: threads that stop after some looks."""

    def __init__(self, looks: int | None) -> None:
        self.looks = looks

    def running(self) -> int:
        if self.looks is None:
            return 1
        self.looks -= 1
        return max(self.looks, 0)


def test_the_process_ends_when_the_threads_have_stopped():
    codes = []
    main.finish(Threads(2), grace=5, exit_now=codes.append)
    assert codes == [0]


def test_the_process_ends_after_the_grace_time_anyway(caplog):
    codes = []
    with caplog.at_level(logging.INFO, "media_fetcher"):
        main.finish(Threads(None), grace=0.2, exit_now=codes.append)
    assert codes == [0] and "still running" in caplog.text


def options(**changes):
    from media_fetcher.config import Config

    base = dict(
        token="",
        trust_home_assistant=True,
        max_jobs=2,
        keep_minutes=60,
        max_size_mb=2000,
        allow_any_site=False,
        log_level="INFO",
    )
    return Config(**(base | changes))


def test_only_a_trusted_home_assistant_passes_without_the_token():
    assert main.trusted_peers(options()) == frozenset({"172.30.32.1"})
    assert main.trusted_peers(options(trust_home_assistant=False)) == frozenset()


def test_the_log_says_who_gets_in():
    assert "not let in" in main.access_line(options())
    assert "other clients take the token" in main.access_line(options(token="t"))
    assert "Home Assistant included" in main.access_line(
        options(token="t", trust_home_assistant=False)
    )
    assert "nobody is let in" in main.access_line(options(trust_home_assistant=False))


def test_the_hostname_comes_from_the_environment_else_the_system(monkeypatch):
    monkeypatch.setenv("HOSTNAME", "a0d7b954-media-fetcher")
    assert main.hostname() == "a0d7b954-media-fetcher"
    monkeypatch.delenv("HOSTNAME")
    monkeypatch.setattr(main.socket, "gethostname", lambda: "from-the-system")
    assert main.hostname() == "from-the-system"


class Expiring:
    """Stands in for the job manager in the expire loop: the first call
    fails, then it counts."""

    def __init__(self) -> None:
        self.calls = 0

    def expire(self) -> int:
        self.calls += 1
        if self.calls == 1:
            raise OSError("disk gone")
        return 0


async def test_expiring_goes_on_after_a_failure(monkeypatch, caplog):
    monkeypatch.setattr(main, "EXPIRE_EVERY", 0.01)
    manager = Expiring()
    task = asyncio.create_task(main.expire_loop(manager))
    deadline = time.monotonic() + 5
    while manager.calls < 3 and time.monotonic() < deadline:
        await asyncio.sleep(0.01)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    assert manager.calls >= 3
    assert "Expiring jobs failed" in caplog.text and "disk gone" in caplog.text


class Stopping:
    """Stands in for the job manager while the service runs."""

    def __init__(self) -> None:
        self.stopped = False

    def snapshots(self):
        return []

    def shutdown(self) -> None:
        self.stopped = True


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def test_the_service_answers_until_a_stop_signal(monkeypatch, caplog):
    port = free_port()
    monkeypatch.setattr(main, "PORT", port)
    monkeypatch.setenv("HOSTNAME", "a0d7b954-media-fetcher")
    manager = Stopping()
    versions = {"yt_dlp": "2026.12.12", "js_runtime": "deno 2.9.9", "ffmpeg": "7.1.5"}
    cfg = options(token="t", trust_home_assistant=False)
    built = {}

    def create_app(*args, **kwargs):
        built.update(kwargs)
        return real_create_app(*args, **kwargs)

    real_create_app = main.create_app
    monkeypatch.setattr(main, "create_app", create_app)
    with caplog.at_level(logging.INFO, "media_fetcher"):
        task = asyncio.create_task(main.serve(cfg, manager, versions, "0.7.4"))
        base = f"http://127.0.0.1:{port}/api/v1"
        async with aiohttp.ClientSession() as session:
            deadline = time.monotonic() + 5
            while True:
                try:
                    async with session.get(f"{base}/health") as resp:
                        health = await resp.json()
                    break
                except aiohttp.ClientConnectionError:
                    assert time.monotonic() < deadline, "the service did not start"
                    await asyncio.sleep(0.02)
            assert health == {"ok": True, "version": "0.7.4", **versions}
            # Home Assistant's address is not trusted either; the settings
            # link uses the app's slug, the page shows the options in use
            assert built["core_peers"] == frozenset() and built["slug"] == "a0d7b954_media_fetcher"
            assert built["settings"] == {
                "trust_home_assistant": False,
                "max_jobs": 2,
                "keep_minutes": 60,
                "max_size_mb": 2000,
                "allow_any_site": False,
                "token_set": True,
            }
            # The token from the options guards the API; Home Assistant is not trusted
            async with session.get(f"{base}/jobs") as resp:
                assert resp.status == 401
            async with session.get(f"{base}/jobs", headers={"Authorization": "Bearer t"}) as resp:
                assert resp.status == 200
            assert not task.done()
            os.kill(os.getpid(), signal.SIGTERM)
            await asyncio.wait_for(task, 5)
            assert manager.stopped
            with pytest.raises(aiohttp.ClientConnectionError):
                await session.get(f"{base}/health")
    assert f"API on port {port}: every client, Home Assistant included" in caplog.text
    assert "Stopping" in caplog.text


def test_unusable_options_end_the_start_with_the_reason(monkeypatch, caplog):
    def broken():
        raise main.cfg_module.ConfigError("max_jobs must be a whole number from 1 to 10")

    monkeypatch.setattr(main.cfg_module, "load", broken)
    monkeypatch.setattr(main, "serve", None)  # never reached
    with pytest.raises(SystemExit) as stop:
        main.main()
    assert stop.value.code == 1
    assert "max_jobs must be a whole number from 1 to 10" in caplog.text


def test_the_start_wires_the_options_into_the_jobs_and_warns_of_missing_tools(
    monkeypatch, tmp_path, caplog
):
    cfg = options(
        max_jobs=3, keep_minutes=5, max_size_mb=12, allow_any_site=True, log_level="DEBUG"
    )
    monkeypatch.setattr(main.cfg_module, "load", lambda: cfg)
    monkeypatch.setattr(
        main, "versions", lambda: {"yt_dlp": "2026.12.12", "js_runtime": None, "ffmpeg": None}
    )
    monkeypatch.setattr(main, "JOBS", tmp_path / "jobs")
    monkeypatch.setenv("APP_VERSION", "0.7.4")
    seen = {}

    async def serve(cfg_, manager, found, version):
        seen.update(cfg=cfg_, manager=manager, found=found, version=version)

    monkeypatch.setattr(main, "serve", serve)
    monkeypatch.setattr(main, "finish", lambda manager: seen.update(finished=manager))
    with caplog.at_level(logging.INFO, "media_fetcher"):
        main.main()
    manager = seen["manager"]
    assert seen["cfg"] is cfg and seen["version"] == "0.7.4" and seen["finished"] is manager
    assert manager.root == tmp_path / "jobs" and manager.root.is_dir()
    assert manager.max_jobs == 3 and manager.keep == 300
    assert manager.fetcher.allow_any_site is True and manager.fetcher.max_size == 12 * main.MB
    assert "Media Fetcher 0.7.4" in caplog.text
    assert "JavaScript runtime none, ffmpeg none" in caplog.text
    assert "No JavaScript runtime" in caplog.text and "No ffmpeg" in caplog.text
    manager.shutdown()


def test_a_complete_install_starts_without_warnings(monkeypatch, tmp_path, caplog):
    monkeypatch.setattr(main.cfg_module, "load", lambda: options())
    monkeypatch.setattr(
        main,
        "versions",
        lambda: {"yt_dlp": "2026.12.12", "js_runtime": "deno 2.9.9", "ffmpeg": "7.1.5"},
    )
    monkeypatch.setattr(main, "JOBS", tmp_path / "jobs")

    async def serve(*args):
        pass

    monkeypatch.setattr(main, "serve", serve)
    monkeypatch.setattr(main, "finish", lambda manager: manager.shutdown())
    with caplog.at_level(logging.INFO, "media_fetcher"):
        main.main()
    assert "JavaScript runtime deno 2.9.9, ffmpeg 7.1.5" in caplog.text
    assert "No JavaScript runtime" not in caplog.text and "No ffmpeg" not in caplog.text
