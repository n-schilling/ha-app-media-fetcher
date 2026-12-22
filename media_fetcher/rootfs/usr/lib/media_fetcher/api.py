"""The HTTP API under /api/v1 and a status page for Home Assistant's ingress.

Every endpoint but health and the OpenAPI definition needs "Authorization:
Bearer <token>", unless the request comes from Home Assistant Core, which the
app knows by its address in the app network, and the option
trust_home_assistant is on; without a token in the options nobody else gets
in. Errors are JSON: {"error": {"code": "...", "message": "..."}}.

The page at / is HTML for Home Assistant's ingress and answers only the
ingress proxy, so only administrators see it. It shows versions, the options in use
and the jobs, never the token, and has a form that starts a job and a
download link for every finished one. Its own endpoints (/jobs, /jobs/{id},
/jobs/{id}/file) are the API's without the token: the ingress session is
the lock, and the writing ones take JSON with an X-Requested-With header
only, which a form on another site cannot send.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import functools
import hmac
import html
import json
import logging
from pathlib import Path
import re
import secrets
import time
from typing import TypedDict
import unicodedata
from urllib.parse import quote, urlsplit

from aiohttp import web
from aiohttp.typedefs import Handler

from .fetcher import KINDS, Fetcher, FetchError, Versions
from .jobs import JobManager, JobView, NotReady

PORT = 8099
API = "/api/v1"
HEALTH = f"{API}/health"
OPENAPI = Path(__file__).with_name("openapi.yaml")
OPENAPI_PATH = f"{API}/openapi.yaml"
INGRESS_PEER = "172.30.32.2"  # the Supervisor's ingress proxy
CORE_PEER = "172.30.32.1"  # Home Assistant Core: the host's side of the app network
INGRESS_HEADER = "X-Forwarded-Prefix"  # the ingress path prefix for the page's links
PAGE_HEADER = "X-Requested-With"  # on the page's own POST and DELETE
INGRESS_PATH = re.compile(r"/api/hassio_ingress/[A-Za-z0-9_-]+/?")
FILENAME = re.compile(r"[^\w\-. ]+")
ASCII_FILENAME = re.compile(r"[^A-Za-z0-9\-. ]+")
URL_LENGTH = 2048
BODY_LENGTH = 64 * 1024
DEFAULT_FORMAT = {"audio": "m4a", "video": "mp4"}
STATUS_CODES = {
    400: "bad_request",
    404: "not_found",
    405: "method_not_allowed",
    413: "too_large",
    415: "unsupported_media_type",
}
# Error codes of a job that mean the request itself is refused, by status
REFUSED = {"invalid_url": 400, "insufficient_storage": 507}
CONTROL = re.compile(r"[\x00-\x20\x7f]")


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


class Settings(TypedDict, total=False):
    """The options in use, for the page; the token only as whether it is set."""

    trust_home_assistant: bool
    max_jobs: int
    keep_minutes: int
    max_size_mb: int
    allow_any_site: bool
    token_set: bool


class JobCreated(TypedDict):
    """The answer to a new job (openapi.yaml, JobCreated)."""

    id: str
    state: str


@dataclass
class Context:
    manager: JobManager
    token: str  # for clients other than Home Assistant Core; "" when none
    versions: Versions
    version: str  # the app's
    page_peers: frozenset[str]  # who may see the status page: the ingress proxy
    core_peers: frozenset[str]  # who needs no token: Home Assistant Core, or nobody
    slug: str | None = None  # for the link to the app's settings
    settings: Settings = field(default_factory=lambda: Settings())
    probes: int = 0  # info requests running now; at most max_jobs


CTX = web.AppKey("ctx", Context)


def error(status: int, code: str, message: str, **headers: str) -> web.Response:
    return web.json_response(
        {"error": {"code": code, "message": message}}, status=status, headers=headers
    )


@web.middleware
async def errors(request: web.Request, handler: Handler) -> web.StreamResponse:
    try:
        return await handler(request)
    except ApiError as err:
        return error(err.status, err.code, err.message)
    except web.HTTPException as err:
        if err.status >= 400 and (request.path.startswith(API) or request.path.startswith("/jobs")):
            return error(err.status, STATUS_CODES.get(err.status, "error"), err.reason or "error")
        raise


def bearer_ok(request: web.Request, token: str) -> bool:
    scheme, _, value = request.headers.get("Authorization", "").partition(" ")
    # As bytes: compare_digest refuses strings with characters beyond ASCII
    return (
        bool(token)
        and scheme.lower() == "bearer"
        and hmac.compare_digest(value.strip().encode(), token.encode())
    )


# Every answer that brings no policy of its own (JSON, files, the icon, errors)
# may load, run and be framed by nothing but Home Assistant
STRICT_CSP = "default-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'self'"


async def security_headers(request: web.Request, response: web.StreamResponse) -> None:
    """Every answer, files and errors included: browsers take the content
    type as given and never guess one, the ingress path with its token never
    leaves Home Assistant as a referrer, and nothing is cached but what says
    so itself (the icon)."""
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers.setdefault("Content-Security-Policy", STRICT_CSP)
    response.headers.setdefault("Cache-Control", "no-store")


@web.middleware
async def auth(request: web.Request, handler: Handler) -> web.StreamResponse:
    """Home Assistant Core is known by the connection's own address (never a
    forwarded header); everyone else needs the token from the options."""
    if request.path.startswith(API) and request.path not in (HEALTH, OPENAPI_PATH):
        ctx = request.app[CTX]
        if request.remote not in ctx.core_peers and not bearer_ok(request, ctx.token):
            message = (
                "a valid bearer token is required"
                if ctx.token
                else "no token is set: only Home Assistant may call the API"
                if ctx.core_peers
                else "no token is set and Home Assistant is not trusted: nobody may call the API"
            )
            return error(401, "unauthorized", message, **{"WWW-Authenticate": "Bearer"})
    return await handler(request)


# --- requests --------------------------------------------------------------------------------
async def json_body(request: web.Request) -> dict[str, object]:
    if request.content_length and request.content_length > BODY_LENGTH:
        raise ApiError(413, "too_large", "the request body is too large")
    try:
        data = json.loads(await request.text() or "null")
    except ValueError as err:
        raise ApiError(400, "invalid_json", f"the body is no JSON: {err}") from err
    if not isinstance(data, dict):
        raise ApiError(400, "invalid_json", "the body must be a JSON object")
    return data


def valid_url(value: object) -> str:
    if not isinstance(value, str) or not value or len(value) > URL_LENGTH or CONTROL.search(value):
        raise ApiError(400, "invalid_url", "url must be an http or https address")
    try:
        parts = urlsplit(value)
        hostname = parts.hostname
    except ValueError as err:
        raise ApiError(400, "invalid_url", f"url is malformed: {err}") from err
    if parts.scheme not in ("http", "https") or not hostname:
        raise ApiError(400, "invalid_url", "url must be an http or https address")
    return value


def job_request(data: dict[str, object]) -> tuple[str, str, str, int | None]:
    url = valid_url(data.get("url"))
    kind = data.get("kind")
    # A string first: a list or an object cannot be looked up in KINDS
    if not isinstance(kind, str) or kind not in KINDS:
        raise ApiError(400, "invalid_request", "kind must be audio or video")
    fmt = data.get("format", DEFAULT_FORMAT[kind])
    if fmt not in KINDS[kind]:
        raise ApiError(
            400, "invalid_request", f"format for {kind} must be one of {', '.join(KINDS[kind])}"
        )
    max_duration = data.get("max_duration")
    if max_duration is not None and (
        isinstance(max_duration, bool) or not isinstance(max_duration, int) or max_duration <= 0
    ):
        raise ApiError(
            400, "invalid_request", "max_duration must be a whole number of seconds above 0"
        )
    return url, kind, fmt, max_duration


# --- handlers --------------------------------------------------------------------------------
async def health(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    return web.json_response({"ok": True, "version": ctx.version, **ctx.versions})


def refused(err: FetchError) -> ApiError:
    return ApiError(REFUSED.get(err.code, 422), err.code, err.message)


async def info(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    url = valid_url((await json_body(request)).get("url"))
    # A probe can take minutes on a slow site: refuse more than max_jobs at a
    # time instead of queueing them
    if ctx.probes >= ctx.manager.max_jobs:
        raise ApiError(
            429, "busy", f"{ctx.manager.max_jobs} links are being looked at, try again later"
        )
    ctx.probes += 1
    try:
        loop = asyncio.get_running_loop()
        result = await loop.run_in_executor(ctx.manager.probe_pool, ctx.manager.fetcher.info, url)
    except FetchError as err:
        raise refused(err) from err
    finally:
        ctx.probes -= 1
    return web.json_response(result)


def admit(fetcher: Fetcher, url: str, directory: Path) -> None:
    """Whether a job may start: a public link and room on the partition.
    Blocking (it resolves the host): call it from a thread."""
    fetcher.check(url)
    if not fetcher.space_left(directory):
        raise FetchError("insufficient_storage", "less than 1 GiB is free on the data partition")


async def start_job(request: web.Request) -> JobCreated:
    ctx = request.app[CTX]
    url, kind, fmt, max_duration = job_request(await json_body(request))
    try:
        # In the default executor, never behind the probes of the info endpoint
        await asyncio.to_thread(admit, ctx.manager.fetcher, url, ctx.manager.root)
    except FetchError as err:
        raise refused(err) from err
    job = ctx.manager.create(url, kind, fmt, max_duration)
    if job is None:
        raise ApiError(429, "busy", f"{ctx.manager.max_jobs} jobs are running, try again later")
    return {"id": job.id, "state": "queued"}


async def create_job(request: web.Request) -> web.Response:
    return web.json_response(await start_job(request), status=201)


async def list_jobs(request: web.Request) -> web.Response:
    return web.json_response(request.app[CTX].manager.snapshots())


async def get_job(request: web.Request) -> web.Response:
    job = request.app[CTX].manager.snapshot(request.match_info["id"])
    if job is None:
        raise ApiError(404, "not_found", "no such job")
    return web.json_response(job)


def file_response(request: web.Request, by_title: bool = False) -> web.StreamResponse:
    """The file of a done job, named after its id, or after its title for
    the page's download link."""
    manager = request.app[CTX].manager
    job_id = request.match_info["id"]
    try:
        found = manager.file(job_id)
    except NotReady as state:
        raise ApiError(409, "not_ready", f"the job is {state}") from None
    if found is None:
        raise ApiError(404, "not_found", "no such job")
    path, content_type, name = found
    if not path.is_file():
        raise ApiError(404, "not_found", "the file is gone")
    title = None
    if by_title:
        job = manager.snapshot(job_id)
        title = FILENAME.sub(" ", (job and job["title"]) or "").strip()[:80].strip(" .")
    return web.FileResponse(
        path,
        headers={
            "Content-Type": content_type,
            "Content-Disposition": disposition(title, path.suffix, name),
        },
    )


def disposition(title: str | None, suffix: str, fallback: str) -> str:
    """An attachment named after the title: plain ASCII in filename, for
    every client, and the title as it is in filename* (RFC 6266)."""
    if not title:
        return f'attachment; filename="{fallback}"'
    plain = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode()
    plain = " ".join(ASCII_FILENAME.sub(" ", plain).split()).strip(" .")
    name = f"{plain}{suffix}" if plain else fallback
    full = f"{title}{suffix}"
    if full == name:
        return f'attachment; filename="{name}"'
    return f"attachment; filename=\"{name}\"; filename*=UTF-8''{quote(full, safe='')}"


async def get_file(request: web.Request) -> web.StreamResponse:
    return file_response(request)


async def openapi(request: web.Request) -> web.StreamResponse:
    return web.FileResponse(
        OPENAPI,
        headers={"Content-Type": "application/yaml; charset=utf-8", "Cache-Control": "no-store"},
    )


async def delete_job(request: web.Request) -> web.Response:
    # Deleting a large file takes a while; the API keeps answering
    if not await asyncio.to_thread(request.app[CTX].manager.delete, request.match_info["id"]):
        raise ApiError(404, "not_found", "no such job")
    return web.Response(status=204)


# --- the page's own endpoints: the ingress session is the lock ----------------------------------
def page_only(request: web.Request, writing: bool = False) -> None:
    if request.remote not in request.app[CTX].page_peers:
        raise ApiError(403, "forbidden", "only through Home Assistant")
    if writing and not request.headers.get(PAGE_HEADER):
        raise ApiError(400, "bad_request", f"the page sends {PAGE_HEADER}")


async def page_create_job(request: web.Request) -> web.Response:
    page_only(request, writing=True)
    return web.json_response(await start_job(request), status=201)


async def page_delete_job(request: web.Request) -> web.Response:
    page_only(request, writing=True)
    return await delete_job(request)


async def page_file(request: web.Request) -> web.StreamResponse:
    page_only(request)
    return file_response(request, by_title=True)


# --- the status page -----------------------------------------------------------------------------
# Home Assistant's look, the same file in every app (ha.css), then this
# page's own rules
HA_CSS = Path(__file__).resolve().parents[2] / "local/share/ha-app/ha.css"
# Home Assistant's language for the page (cookie ha_lang), shared like the
# stylesheet; it runs first, in the page's one script
HA_LANG_JS = HA_CSS.with_name("ha-lang.js")
# Home Assistant's frame (narrow, the phone's insets, its own bar off on a
# phone, the menu button), shared the same way; it runs right after ha-lang.js
HA_FRAME_JS = HA_CSS.with_name("ha-frame.js")
# The app's store icon at the left of the header (a single view: icon and
# name, after the menu button), copied into the image next to the
# stylesheet; the page links it as icon.png, relative to the ingress path
APP_ICON_FILE = HA_CSS.with_name("icon.png")


def app_icon() -> bytes | None:
    try:
        return APP_ICON_FILE.read_bytes()
    except OSError:
        logging.getLogger(__name__).warning("Icon %s missing", APP_ICON_FILE)
        return None


APP_ICON = app_icon()
APP_ICON_TAG = '<img class="brand" src="icon.png" alt="" width="24" height="24">'
STYLE = """
section.fetch {
  margin: 0 auto; padding: 16px 16px 0; max-width: 1040px;
  padding-right: calc(16px + var(--ha-inset-right)); padding-left: calc(16px + var(--ha-inset-left));
}
section.fetch .card { margin-bottom: 0; }
#fetch { display: flex; flex-wrap: wrap; align-items: flex-end; gap: 8px 16px; }
#fetch .field { margin-top: 0; }
#fetch .url { flex: 1 1 320px; min-width: 0; }
#fetch .field input, #fetch .field select { height: 46px; }
#fetch .button { margin-bottom: 3px; }
#message { margin: 12px 0 0; min-height: 1.5em; }
.busy { color: var(--primary-color); }
a.download { font-weight: var(--ha-font-weight-medium); }
.list .button { height: 32px; padding: 0 12px; }
.list td.title { min-width: 180px; word-break: break-word; }
@media (max-width: 600px) {
  section.fetch { padding: 8px calc(8px + var(--ha-inset-right)) 0 calc(8px + var(--ha-inset-left)); }
  /* One block per job: state and button, then title, then result */
  .list tr:has(th) { display: none; }
  .list tr { display: grid; grid-template-columns: 1fr auto; align-items: center; padding: 8px 16px;
    border-top: 1px solid var(--divider-color); }
  .list tr:nth-child(2) { border-top: 0; }
  .list td, .list td:first-child { display: block; height: auto; padding: 2px 0; border: 0; }
  .list td:last-child { grid-column: 2; grid-row: 1; }
  .list td.title, .list td.result { grid-column: 1 / -1; min-width: 0; }
  .list td.result .sub, .list td.opt { display: none; }
}
"""
# Takes Home Assistant's theme from the page around the ingress frame (same
# origin) and swaps in a fresh copy of the page every REFRESH seconds
THEME_VARS = (
    "primary-background-color",
    "secondary-background-color",
    "card-background-color",
    "primary-text-color",
    "secondary-text-color",
    "disabled-text-color",
    "text-primary-color",
    "divider-color",
    "primary-color",
    "success-color",
    "warning-color",
    "error-color",
    "info-color",
    "sidebar-background-color",
    "sidebar-text-color",
    "sidebar-icon-color",
    "app-header-border-bottom",
    "ha-card-border-radius",
    "ha-card-border-width",
    "ha-card-border-color",
    "ha-card-box-shadow",
    "ha-font-family-body",
    "header-height",
)
REFRESH = 10
# In the head, so the version line stays the last element of the body; the
# rest waits for the document
SCRIPT = """(() => {
  try {
    const outer = window.parent.document.documentElement;
    if (outer !== document.documentElement) {
      const take = () => {
        const theme = getComputedStyle(outer), own = document.documentElement.style;
        for (const n of NAMES) { const v = theme.getPropertyValue("--" + n).trim(); if (v) own.setProperty("--" + n, v); }
        const ha = window.parent.document.querySelector("home-assistant");
        if (ha && ha.hass) own.colorScheme = ha.hass.themes.darkMode ? "dark" : "light";
      };
      take();
      new MutationObserver(take).observe(outer, { attributes: true, attributeFilter: ["style", "class"] });
    }
  } catch (e) {}
  document.addEventListener("DOMContentLoaded", () => {
    const update = async () => {
      try {
        const page = await fetch(location.href, { cache: "no-store" });
        if (!page.ok) return;
        // The body only: parsing the head's styles, whose nonce belongs to
        // the other response, would report a CSP violation each time
        const text = await page.text();
        const doc = new DOMParser().parseFromString(text.slice(text.indexOf("<body")), "text/html");
        document.querySelector("main").replaceWith(doc.querySelector("main"));
        // The stamp in the header says when the data were read
        const stamp = doc.querySelector("header .stamp"), own = document.querySelector("header .stamp");
        if (stamp && own) own.textContent = stamp.textContent;
      } catch (e) {}
    };
    setInterval(update, REFRESH * 1000);
    // The form and the buttons talk to the page's own endpoints, under the
    // ingress path Home Assistant's ingress proxy tells us
    const base = document.body.dataset.base || "";
    // The page's own texts in its language, from the server
    const text = JSON.parse(document.body.dataset.text || "{}");
    const headers = { "Content-Type": "application/json", "X-Requested-With": "media-fetcher" };
    const say = (text, bad) => {
      const m = document.querySelector("#message");
      m.textContent = text;
      m.className = bad ? "error" : "muted";
    };
    document.querySelector("#fetch").addEventListener("submit", async (event) => {
      event.preventDefault();
      const form = event.target, [kind, format] = form.target.value.split("/");
      const body = { url: form.url.value.trim(), kind, format };
      say(text.starting);
      try {
        const resp = await fetch(base + "/jobs", { method: "POST", headers, body: JSON.stringify(body) });
        const data = await resp.json();
        if (!resp.ok) { say((data.error && data.error.message) || resp.statusText, true); return; }
        say(text.started.replace("ID", data.id));
        form.url.value = "";
        update();
      } catch (e) { say(text.failed + e, true); }
    });
    document.addEventListener("click", async (event) => {
      if (event.target.closest("#refresh")) { event.preventDefault(); location.reload(); return; }
      const button = event.target.closest("button[data-delete]");
      if (!button) return;
      button.disabled = true;
      try {
        const resp = await fetch(base + "/jobs/" + button.dataset.delete, { method: "DELETE", headers });
        if (!resp.ok) { const data = await resp.json(); say((data.error && data.error.message) || resp.statusText, true); }
      } catch (e) { say(text.failed + e, true); }
      update();
    });
  });
})();""".replace("NAMES", json.dumps(THEME_VARS)).replace("REFRESH", str(REFRESH))
TARGETS = (("Audio", "audio", KINDS["audio"]), ("Video", "video", KINDS["video"]))
# Material Design Icons (Apache 2.0), as Home Assistant draws them
MENU_ICON = "M3,6H21V8H3V6M3,11H21V13H3V11M3,16H21V18H3V16Z"
REFRESH_ICON = (
    "M17.65,6.35C16.2,4.9 14.21,4 12,4A8,8 0 0,0 4,12A8,8 0 0,0 12,20C15.73,20 18.84,17.45 19.73,14H17.65C16.83,"
    "16.33 14.61,18 12,18A6,6 0 0,1 6,12A6,6 0 0,1 12,6C13.66,6 15.14,6.69 16.22,7.78L13,11H20V4L17.65,6.35Z"
)
SETTINGS_ICON = (
    "M12,8A4,4 0 0,1 16,12A4,4 0 0,1 12,16A4,4 0 0,1 8,12A4,4 0 0,1 12,8M12,10A2,2 0 0,0 10,12A2,2 0 0,0 "
    "12,14A2,2 0 0,0 14,12A2,2 0 0,0 12,10M10,22C9.75,22 9.54,21.82 9.5,21.58L9.13,18.93C8.5,18.68 "
    "7.96,18.34 7.44,17.94L4.95,18.95C4.73,19.03 4.46,18.95 4.34,18.73L2.34,15.27C2.21,15.05 2.27,14.78 "
    "2.46,14.63L4.57,12.97L4.5,12L4.57,11L2.46,9.37C2.27,9.22 2.21,8.95 2.34,8.73L4.34,5.27C4.46,5.05 "
    "4.73,4.96 4.95,5.05L7.44,6.05C7.96,5.66 8.5,5.32 9.13,5.07L9.5,2.42C9.54,2.18 9.75,2 10,2H14C14.25,2 "
    "14.46,2.18 14.5,2.42L14.87,5.07C15.5,5.32 16.04,5.66 16.56,6.05L19.05,5.05C19.27,4.96 19.54,5.05 "
    "19.66,5.27L21.66,8.73C21.79,8.95 21.73,9.22 21.54,9.37L19.43,11L19.5,12L19.43,13L21.54,14.63C21.73,"
    "14.78 21.79,15.05 21.66,15.27L19.66,18.73C19.54,18.95 19.27,19.04 19.05,18.95L16.56,17.95C16.04,18.34 "
    "15.5,18.68 14.87,18.93L14.5,21.58C14.46,21.82 14.25,22 14,22H10M11.25,4L10.88,6.61C9.68,6.86 8.62,7.5 "
    "7.85,8.39L5.44,7.35L4.69,8.65L6.8,10.2C6.4,11.37 6.4,12.64 6.8,13.8L4.68,15.36L5.43,16.66L7.86,15.62C8.63,"
    "16.5 9.68,17.14 10.87,17.38L11.24,20H12.76L13.13,17.39C14.32,17.14 15.37,16.5 16.14,15.62L18.57,16.66L19.32,"
    "15.36L17.2,13.81C17.6,12.64 17.6,11.37 17.2,10.2L19.31,8.65L18.56,7.35L16.15,8.39C15.38,7.5 14.32,6.86 "
    "13.12,6.62L12.75,4H11.25Z"
)
STATE_CLASS = {"done": "ok", "failed": "error", "cancelled": "muted", "queued": "muted"}

esc = html.escape


@functools.cache
def ha_css() -> str:
    return HA_CSS.read_text()


@functools.cache
def page_script() -> str:
    """ha-lang.js first, then ha-frame.js, then the page's own code: one script."""
    return HA_LANG_JS.read_text() + HA_FRAME_JS.read_text() + SCRIPT


class Text(TypedDict):
    """The page's texts in one language."""

    menu: str
    as_of: str
    refresh: str
    settings: str
    options: str
    fetch: str
    jobs: str
    service: str
    link: str
    format: str
    keep: str
    hint: str
    starting: str
    started: str
    failed: str
    no_jobs: str
    state: str
    title: str
    kind: str
    result: str
    of: str
    download: str
    cancel: str
    remove: str
    not_probed: str
    runtime: str
    none: str
    api_definition: str
    api_token: str
    token_others: str
    token_all: str
    token_ha_only: str
    token_nobody: str
    trust: str
    yes: str
    no: str
    max_jobs: str
    keep_minutes: str
    max_size: str
    any_site: str
    states: dict[str, str]


# The page's texts; German for Home Assistant in German, else English
TEXT: dict[str, Text] = {
    "en": {
        "menu": "Menu",
        "as_of": "As of",
        "refresh": "Refresh",
        "settings": "Settings",
        "options": "Options in use",
        "fetch": "Fetch",
        "jobs": "Jobs",
        "service": "Service",
        "link": "Link",
        "format": "Format",
        "keep": " (keep the source format)",
        "hint": "Paste a link, pick a format, and download the file from the list below when the job is done.",
        "starting": "Starting …",
        "started": "Job ID started; the download link appears below when it is done.",
        "failed": "The request failed: ",
        "no_jobs": "No jobs.",
        "state": "State",
        "title": "Title",
        "kind": "Kind",
        "result": "Result",
        "of": "of",
        "download": "Download",
        "cancel": "Cancel",
        "remove": "Remove",
        "not_probed": "(not probed yet)",
        "runtime": "JavaScript runtime",
        "none": "none",
        "api_definition": "API definition",
        "api_token": "API token",
        "token_others": "from the options, for clients other than Home Assistant",
        "token_all": "from the options, for every client",
        "token_ha_only": "none: Home Assistant only",
        "token_nobody": "none: nobody gets in",
        "trust": "Trust Home Assistant",
        "yes": "yes",
        "no": "no",
        "max_jobs": "Concurrent jobs",
        "keep_minutes": "Keep finished jobs",
        "max_size": "Largest file",
        "any_site": "Allow any site",
        "states": {
            "queued": "queued",
            "probing": "probing",
            "downloading": "downloading",
            "converting": "converting",
            "done": "done",
            "failed": "failed",
            "cancelled": "cancelled",
        },
    },
    "de": {
        "menu": "Menü",
        "as_of": "Stand",
        "refresh": "Aktualisieren",
        "settings": "Einstellungen",
        "options": "Aktive Optionen",
        "fetch": "Abrufen",
        "jobs": "Aufträge",
        "service": "Dienst",
        "link": "Link",
        "format": "Format",
        "keep": " (Format der Quelle behalten)",
        "hint": "Link einfügen, Format wählen und die Datei unten aus der Liste laden, sobald der Auftrag fertig ist.",
        "starting": "Wird gestartet …",
        "started": "Auftrag ID gestartet; der Download-Link erscheint unten, sobald er fertig ist.",
        "failed": "Die Anfrage ist fehlgeschlagen: ",
        "no_jobs": "Keine Aufträge.",
        "state": "Status",
        "title": "Titel",
        "kind": "Art",
        "result": "Ergebnis",
        "of": "von",
        "download": "Herunterladen",
        "cancel": "Abbrechen",
        "remove": "Entfernen",
        "not_probed": "(noch nicht geprüft)",
        "runtime": "JavaScript-Laufzeit",
        "none": "keine",
        "api_definition": "API-Beschreibung",
        "api_token": "API-Token",
        "token_others": "aus den Optionen, für andere Clients als Home Assistant",
        "token_all": "aus den Optionen, für jeden Client",
        "token_ha_only": "keines: nur Home Assistant",
        "token_nobody": "keines: niemand kommt herein",
        "trust": "Home Assistant vertrauen",
        "yes": "ja",
        "no": "nein",
        "max_jobs": "Gleichzeitige Aufträge",
        "keep_minutes": "Fertige Aufträge behalten",
        "max_size": "Größte Datei",
        "any_site": "Beliebige Seiten erlauben",
        "states": {
            "queued": "wartet",
            "probing": "prüft",
            "downloading": "lädt",
            "converting": "wandelt um",
            "done": "fertig",
            "failed": "fehlgeschlagen",
            "cancelled": "abgebrochen",
        },
    },
}


def lang_of(cookie: str | None, accept: str | None = None) -> str:
    """German or English, as Home Assistant's interface shows it.

    The page script keeps Home Assistant's language in the cookie ha_lang
    (share/ha-app/ha-lang.js): German for "de", English for everything else.
    Only without that cookie, German if the browser puts German before English.
    """
    for part in (cookie or "").split(";"):
        name, _, value = part.strip().partition("=")
        if name == "ha_lang":
            return "de" if value.strip().lower() == "de" else "en"
    for part in (accept or "").split(","):
        code = part.split(";")[0].strip().lower()
        if code.startswith(("de", "en")):
            return code[:2]
    return "en"


def _size(n: float | None) -> str:
    if n is None:
        return "–"
    for unit in ("B", "kB", "MB", "GB"):
        if n < 1000 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1000
    return "–"


def _duration(seconds: int | None) -> str:
    if seconds is None:
        return "–"
    return f"{seconds // 60}:{seconds % 60:02d}"


def _kv(rows: list[tuple[str, str]]) -> str:
    return (
        '<table class="kv">'
        + "".join(f"<tr><th>{esc(k)}</th><td>{v}</td></tr>" for k, v in rows)
        + "</table>"
    )


def _job_row(job: JobView, base: str, t: Text) -> str:
    state = job["state"]
    cls = STATE_CLASS.get(state, "busy")
    detail = ""
    if state == "downloading":
        detail = (
            f"{_size(job['done_bytes'])} {t['of']} {_size(job['total_bytes'])}"
            if job["total_bytes"]
            else _size(job["done_bytes"])
        )
    elif state == "done":
        detail = (
            f'<a class="download" href="{esc(base)}/jobs/{esc(job["id"])}/file" download>{t["download"]}</a> '
            f'<span class="muted">{_size(job["size"])}, {esc(job["content_type"] or "")}</span>'
        )
    elif state == "failed" and job["error"]:
        detail = f'<span class="error">{esc(job["error"]["code"])}</span>: {esc(job["error"]["message"])}'
    running = state in ("queued", "probing", "downloading", "converting")
    action = t["cancel"] if running else t["remove"]
    button = (
        f'<button class="button{"" if running else " danger"}" type="button" '
        f'data-delete="{esc(job["id"])}">{action}</button>'
        if state != "cancelled"
        else ""
    )
    title = esc(job["title"] or "") or (
        '<span class="muted">–</span>'
        if state in ("failed", "cancelled")
        else f'<span class="muted">{t["not_probed"]}</span>'
    )
    return (
        f'<tr><td class="nowrap"><span class="{cls}">{esc(t["states"].get(state, state))}</span><span class="sub">{esc(job["id"])}</span></td>'
        f'<td class="title">{title}<span class="sub">{esc(job["url"])}</span></td>'
        f'<td class="nowrap opt">{esc(job["kind"])} / {esc(job["format"])}<span class="sub">{_duration(job["duration"])}</span></td>'
        f'<td class="result">{detail}<span class="sub">{esc(job["created"] or "")}</span></td>'
        f'<td class="nowrap">{button}</td></tr>'
    )


def _form(t: Text) -> str:
    options = "".join(
        f'<optgroup label="{label}">'
        + "".join(
            f'<option value="{kind}/{fmt}"{" selected" if kind == "audio" and fmt == DEFAULT_FORMAT[kind] else ""}>'
            f"{fmt}{t['keep'] if fmt == 'best' else ''}</option>"
            for fmt in formats
        )
        + "</optgroup>"
        for label, kind, formats in TARGETS
    )
    return (
        f'<form id="fetch"><label class="field url"><span>{t["link"]}</span>'
        '<input type="url" name="url" placeholder="https://…" required autocomplete="off"></label>'
        f'<label class="field"><span>{t["format"]}</span><select name="target">{options}</select></label>'
        f'<button class="button filled" type="submit">{t["fetch"]}</button></form>'
        f'<p id="message" class="muted">{t["hint"]}</p>'
    )


def csp(nonce: str) -> str:
    """The page runs its own script and style only, talks to its own
    endpoints only, and opens inside Home Assistant only."""
    return (
        f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
        "connect-src 'self'; img-src 'self'; base-uri 'none'; form-action 'none'; "
        "frame-ancestors 'self'"
    )


def _icon(path: str) -> str:
    return f'<svg viewBox="0 0 24 24" aria-hidden="true"><path d="{path}"/></svg>'


def menu_button(lang: str = "en") -> str:
    """First in the header: the menu button, which opens Home Assistant's
    sidebar (share/ha-app/ha-frame.js); ha.css shows it only when narrow."""
    label = TEXT[lang]["menu"]
    return (
        f'<a class="icon-button menu" href="" data-ha-menu role="button" title="{label}" aria-label="{label}">'
        f"{_icon(MENU_ICON)}</a>"
    )


def header_actions(slug: str | None, now: float, lang: str = "en") -> str:
    """The header every app page of this author has: when the data were
    read (the app's local time), reload, and Home Assistant's settings page
    of the app outside the ingress frame (left out without a slug)."""
    t = TEXT[lang]
    actions = f'<span class="stamp opt">{t["as_of"]} {time.strftime("%H:%M:%S", time.localtime(now))}</span>'
    actions += (
        f'<a class="icon-button" id="refresh" href="" role="button" title="{t["refresh"]}">'
        f"{_icon(REFRESH_ICON)}</a>"
    )
    if slug:
        actions += (
            f'<a class="icon-button" href="/config/app/{esc(slug)}/config" target="_top" '
            f'title="{t["settings"]}">{_icon(SETTINGS_ICON)}</a>'
        )
    return actions


def render(
    ctx: Context,
    jobs: list[JobView],
    base: str = "",
    nonce: str = "",
    now: float | None = None,
    lang: str = "en",
) -> str:
    t = TEXT[lang]
    versions = ctx.versions
    runtime = versions.get("js_runtime")
    ffmpeg = versions.get("ffmpeg")
    service = _kv(
        [
            ("yt-dlp", esc(versions.get("yt_dlp") or "–")),
            (t["runtime"], esc(runtime) if runtime else f'<span class="error">{t["none"]}</span>'),
            ("ffmpeg", esc(ffmpeg) if ffmpeg else f'<span class="error">{t["none"]}</span>'),
            (
                t["api_definition"],
                f'<a class="download" href="{esc(base)}{OPENAPI_PATH}" download="media-fetcher-openapi.yaml">'
                "openapi.yaml</a>",
            ),
        ]
    )
    s = ctx.settings
    settings = _kv(
        [
            (
                t["api_token"],
                (t["token_others"] if s.get("trust_home_assistant", True) else t["token_all"])
                if s.get("token_set")
                else t["token_ha_only"]
                if s.get("trust_home_assistant", True)
                else t["token_nobody"],
            ),
            (t["trust"], t["yes"] if s.get("trust_home_assistant", True) else t["no"]),
            (t["max_jobs"], esc(str(s.get("max_jobs", "–")))),
            (t["keep_minutes"], f"{esc(str(s.get('keep_minutes', '–')))} min"),
            (t["max_size"], f"{esc(str(s.get('max_size_mb', '–')))} MB"),
            (t["any_site"], t["yes"] if s.get("allow_any_site") else t["no"]),
        ]
    )
    rows = "".join(_job_row(job, base, t) for job in jobs)
    table = (
        f'<div class="scroll"><table class="list"><tr><th>{t["state"]}</th><th>{t["title"]}</th>'
        f'<th class="opt">{t["kind"]}</th><th>{t["result"]}</th><th></th></tr>{rows}</table></div>'
        if jobs
        else f'<div class="content"><p class="muted">{t["no_jobs"]}</p></div>'
    )
    actions = header_actions(ctx.slug, time.time() if now is None else now, lang)
    say = json.dumps({k: t[k] for k in ("starting", "started", "failed")}, ensure_ascii=False)
    return (
        f'<!doctype html><html lang="{lang}"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover"><title>Media Fetcher</title>'
        f'<style nonce="{esc(nonce)}">{ha_css()}</style><style nonce="{esc(nonce)}">{STYLE}</style>'
        f'<script nonce="{esc(nonce)}">{page_script()}</script></head>'
        f'<body data-base="{esc(base)}" data-text="{esc(say)}">'
        # As Home Assistant's own pages: the menu button (narrow only); a single
        # view, so the app's icon and name, no tabs; then the actions
        f'<header>{menu_button(lang)}{APP_ICON_TAG}<h1 class="name">Media Fetcher</h1>'
        f'<div class="actions">{actions}</div></header>'
        f'<section class="fetch"><div class="card"><h2>{t["fetch"]}</h2>'
        f'<div class="content">{_form(t)}</div></div></section><main>'
        f'<div class="card"><h2>{t["jobs"]}</h2>{table}</div>'
        f'<div class="cards"><div class="card"><h2>{t["service"]}</h2><div class="content">{service}</div></div>'
        f'<div class="card"><h2>{t["options"]}</h2><div class="content">{settings}</div></div></div>'
        f'</main><footer class="version">Media Fetcher {esc(ctx.version)}</footer></body></html>'
    )


def ingress_base(request: web.Request) -> str:
    """The path prefix the page's links need: the ingress path Home Assistant's
    ingress proxy sends, nothing when the page is opened directly."""
    base = request.headers.get(INGRESS_HEADER, "")
    return base.rstrip("/") if INGRESS_PATH.fullmatch(base) else ""


async def status_page(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    if request.remote not in ctx.page_peers:
        return web.Response(status=403, text="only through Home Assistant")
    nonce = secrets.token_urlsafe(16)
    lang = lang_of(request.headers.get("Cookie"), request.headers.get("Accept-Language"))
    return web.Response(
        text=render(ctx, ctx.manager.snapshots(), ingress_base(request), nonce, lang=lang),
        content_type="text/html",
        headers={"Cache-Control": "no-store", "Content-Security-Policy": csp(nonce)},
    )


async def icon_file(request: web.Request) -> web.Response:
    if request.remote not in request.app[CTX].page_peers:
        return web.Response(status=403, text="only through Home Assistant")
    if APP_ICON is None:
        return web.Response(status=404, text="not found")
    return web.Response(
        body=APP_ICON, content_type="image/png", headers={"Cache-Control": "max-age=86400"}
    )


# --- the application -------------------------------------------------------------------------
def create_app(
    manager: JobManager,
    token: str,
    versions: Versions,
    version: str,
    page_peers: frozenset[str] = frozenset({INGRESS_PEER}),
    core_peers: frozenset[str] = frozenset({CORE_PEER}),
    slug: str | None = None,
    settings: Settings | None = None,
) -> web.Application:
    app = web.Application(middlewares=[errors, auth], client_max_size=BODY_LENGTH)
    app.on_response_prepare.append(security_headers)
    app[CTX] = Context(
        manager, token, versions, version, page_peers, core_peers, slug, settings or {}
    )
    app.router.add_get(HEALTH, health)
    app.router.add_get(OPENAPI_PATH, openapi)
    app.router.add_post(f"{API}/info", info)
    app.router.add_get(f"{API}/jobs", list_jobs)
    app.router.add_post(f"{API}/jobs", create_job)
    app.router.add_get(f"{API}/jobs/{{id}}", get_job)
    app.router.add_delete(f"{API}/jobs/{{id}}", delete_job)
    app.router.add_get(f"{API}/jobs/{{id}}/file", get_file)
    app.router.add_get("/", status_page)
    app.router.add_get("/icon.png", icon_file)
    app.router.add_post("/jobs", page_create_job)
    app.router.add_delete("/jobs/{id}", page_delete_job)
    app.router.add_get("/jobs/{id}/file", page_file)
    return app
