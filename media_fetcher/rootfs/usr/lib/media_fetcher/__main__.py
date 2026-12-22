"""Runs the service: options, the job manager, the API."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import logging
import os
from pathlib import Path
import signal
import socket
import sys
import time
from typing import NoReturn

from aiohttp import web

from . import config as cfg_module
from .api import OUTER_PORT, PORT, create_app, create_outer_app
from .config import ACCESS_HOME_ASSISTANT, ACCESS_LOCAL, ACCESS_TOKEN
from .fetcher import MB, Fetcher, Versions, versions
from .jobs import JobManager

LOGGER = logging.getLogger("media_fetcher")
JOBS = Path("/data/jobs")
EXPIRE_EVERY = 60
# Seconds the job threads get to stop after the API is down; a running
# conversion does not notice the cancel, and the files go at the next start
GRACE = 5


def hostname() -> str:
    """The container's name in Home Assistant's app network."""
    return os.environ.get("HOSTNAME") or socket.gethostname()


async def expire_loop(manager: JobManager) -> None:
    while True:
        await asyncio.sleep(EXPIRE_EVERY)
        try:
            # Deleting large files takes a while; the API keeps answering
            await asyncio.to_thread(manager.expire)
        except Exception:
            LOGGER.exception("Expiring jobs failed")


def access_line(cfg: cfg_module.Config) -> str:
    """Who gets into the API, for the log at the start."""
    if cfg.access == ACCESS_HOME_ASSISTANT:
        return "Home Assistant only"
    others = "other clients with the token" if cfg.token else "no other clients (no token set)"
    if cfg.access == ACCESS_LOCAL:
        return f"Home Assistant and the home network without a token, {others}"
    return f"Home Assistant without a token, {others}"


def outer_door(cfg: cfg_module.Config) -> bool:
    """Whether the port for the host's network opens; says why when the
    options contradict each other."""
    if cfg.access == ACCESS_HOME_ASSISTANT and cfg.token:
        LOGGER.warning(
            "A token is set, but access is home_assistant: nobody can use the token. "
            "Set access to token to let other clients in"
        )
    if cfg.access == ACCESS_TOKEN and not cfg.token:
        LOGGER.warning("access is token, but no token is set: only Home Assistant gets in")
    return cfg.outer_open


async def serve(cfg: cfg_module.Config, manager: JobManager, found: Versions, version: str) -> None:
    host = hostname()
    app = create_app(
        manager,
        cfg.api_token,
        found,
        version,
        slug=host.replace("-", "_"),
        settings={
            "access": cfg.access,
            "max_jobs": cfg.max_jobs,
            "keep_minutes": cfg.keep_minutes,
            "max_size_mb": cfg.max_size_mb,
            "allow_any_site": cfg.allow_any_site,
            "token_set": bool(cfg.token),
        },
    )
    doors = {PORT: app}
    if outer_door(cfg):
        doors[OUTER_PORT] = create_outer_app(app, cfg.api_token, home=cfg.access == ACCESS_LOCAL)
    runners = []
    for port, door in doors.items():
        runner = web.AppRunner(door, access_log=None)
        runners.append(runner)
        await runner.setup()
        await web.TCPSite(runner, "0.0.0.0", port).start()
    LOGGER.info("API on port %s: %s", " and ".join(map(str, doors)), access_line(cfg))
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    expirer = asyncio.create_task(expire_loop(manager))
    try:
        await stop.wait()
        LOGGER.info("Stopping")
    finally:
        expirer.cancel()
        manager.shutdown()
        await asyncio.gather(*(runner.cleanup() for runner in runners))


def main() -> None:
    try:
        cfg = cfg_module.load()
    except cfg_module.ConfigError as err:
        logging.basicConfig(format="%(asctime)s %(levelname)s %(message)s")
        LOGGER.error("%s", err)
        sys.exit(1)
    logging.basicConfig(
        level=cfg.log_level,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    logging.getLogger("aiohttp").setLevel(logging.WARNING)
    logging.getLogger("asyncio").setLevel(logging.INFO)
    version = os.environ.get("APP_VERSION", "unknown")
    LOGGER.info("Media Fetcher %s", version)
    found = versions()
    LOGGER.info(
        "yt-dlp %s, JavaScript runtime %s, ffmpeg %s",
        found["yt_dlp"],
        found["js_runtime"] or "none",
        found["ffmpeg"] or "none",
    )
    if not found["js_runtime"]:
        LOGGER.warning("No JavaScript runtime: many sites will refuse or fail")
    if not found["ffmpeg"]:
        LOGGER.warning("No ffmpeg: no conversions and no merged video")
    manager = JobManager(
        Fetcher(cfg.allow_any_site, max_size=cfg.max_size_mb * MB),
        JOBS,
        cfg.max_jobs,
        cfg.keep_minutes * 60,
    )
    manager.start()
    asyncio.run(serve(cfg, manager, found, version))
    finish(manager)


def finish(
    manager: JobManager, grace: float = GRACE, exit_now: Callable[[int], NoReturn] = os._exit
) -> None:
    """Ends the process once the job threads have stopped, or after grace
    seconds anyway: Python would otherwise wait for every thread, and a
    conversion or a probe can run for minutes."""
    deadline = time.monotonic() + grace
    while manager.running() and time.monotonic() < deadline:
        time.sleep(0.1)
    if manager.running():
        LOGGER.info(
            "Stopped with %d jobs still running; their files go at the next start",
            manager.running(),
        )
    logging.shutdown()
    exit_now(0)


if __name__ == "__main__":
    main()
