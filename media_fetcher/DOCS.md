# Media Fetcher

A small HTTP service in Home Assistant's app network that fetches audio or video from links [yt-dlp](https://github.com/yt-dlp/yt-dlp) understands, or converts a file you upload, and hands the result to whoever asked: an integration, a script, an automation, or you on the app's page. It brings what yt-dlp needs and Home Assistant's own images do not have: [Deno](https://deno.com/) as a JavaScript runtime, which many sites require today, and ffmpeg for conversions.

It is not tied to one site or one use: `info` tells what a link holds, a job fetches it, or converts a file of your own, as m4a, mp3, opus, flac, wav, mp4 or mkv, and the file is yours to pick up for a while.

## Requirements

- Home Assistant OS (apps need the Supervisor), aarch64 or amd64, Home Assistant 2026.12 or later
- Internet access for the sites you fetch from
- Room on Home Assistant's data partition for the files: up to `max_size_mb` per job while it waits to be picked up; no job runs while less than 1 GiB is free

### What the app may do

- **Ingress:** the page opens in Home Assistant, for administrators only (see [Web page](#web-page)).
- **Port 8099, not mapped by default:** the API for clients outside Home Assistant's app network, only if you map it (see [Who gets in](#who-gets-in)).
- **Nothing more:** no access to the Supervisor's or Home Assistant's API, no host network, no devices, no privileges. The service runs as a user of its own under an AppArmor profile (see [What the app refuses to fetch](#what-the-app-refuses-to-fetch)).
- **Backups** hold the options, not the jobs' files (`backup_exclude: jobs/**`).

## Options

Under **Settings → Apps → Media Fetcher → Configuration**.

| Option | Default | Meaning |
|---|---|---|
| `access` | `home_assistant` | Who may use the API: `home_assistant`, `token` or `local`, see [Who gets in](#who-gets-in) |
| `token` | | API token for everyone but Home Assistant. Counts with `access` set to `token` or `local` |
| `max_jobs` | `2` | From 1 to 8. Jobs that run at the same time, and links `info` looks at at the same time; further requests get `429 busy` until one finishes |
| `keep_minutes` | `60` | From 1 to 1440. Minutes a finished job and its file stay available; then they are deleted. Everything is deleted when the app starts |
| `max_size_mb` | `2000` | From 1 to 100000. Megabytes (millions of bytes) a fetched file may have. A larger one fails with `too_large`: before the download when the site tells the size, during it when it grows past the limit, after a conversion that would make it larger |
| `allow_any_site` | `false` | Also use yt-dlp's *generic* extractor, which tries to fetch media from any public site. Off, only sites yt-dlp has an extractor for are fetched |
| `log_level` | `info` | How much the app writes to its log: `debug` (with every message of yt-dlp, warnings included), `info`, `warning` or `error` |

## Web page

**Open web UI** on the app's page opens a page that only answers Home Assistant's ingress proxy, so only administrators see it. It looks like Home Assistant's own settings, follows the theme in use and never shows the token.

- **Fetch:** paste a link, pick a format (audio m4a, mp3, opus, flac, wav or the source's own format; video mp4, mkv or the source's own container) and press *Fetch*. The job appears in the list below; when it is done, its row has a **Download** link that saves the file under the media's title.
- **Convert a file:** pick an audio or video file of the device you are on and a format, and press *Convert*. The result appears in the list like a fetched one, named after your file.
- **Jobs:** every job with its state, progress or result, and a *Cancel* or *Remove* button. The list refreshes every 10 seconds; jobs started through the API are there too. On a phone each job is one block.
- **Header:** the app's icon and name, the time the page's data were read (*As of …* / *Stand …*, the app's time; hidden on a phone), a button that reloads the page, and the gear that opens the app's options in Home Assistant, like the pages of the author's other apps. The page sits in Home Assistant like its own pages: on a phone the menu button at the left opens Home Assistant's sidebar, Home Assistant's own bar above the app goes away, and the page keeps clear of the notch and the home bar.
- **Service and Options in use:** the versions of yt-dlp, the JavaScript runtime and ffmpeg, a link to download the API definition (`openapi.yaml`), and the options in use but `log_level`; of the token only whether one is set.
- The app's name and version stand at the bottom of the page.

The page speaks the language of your Home Assistant interface (your profile's language): German, else English. It keeps that language in a cookie for this page only; after you change the language in your profile, the page follows the next time you open it, reloading once. Error messages of the API, such as why a job failed, stay in English.

The page talks to endpoints of its own that take no token; the ingress session is their lock, and the ones that change something need an `X-Requested-With` header, which a form on another site cannot send.

## API

Base: `http://<host>:8099/api/v1` in the app network, JSON in and out. The host is the app's name in the app network: its slug with dashes, e.g. `local-media-fetcher` for a locally installed copy. An integration finds the app through the Supervisor's list of installed apps (a slug that ends in `_media_fetcher`, the host name from the slug, port 8099); the app sends no discovery message. The whole API is described in [`openapi.yaml`](rootfs/usr/lib/media_fetcher/openapi.yaml) (OpenAPI 3.1), which the service also serves at `GET /api/v1/openapi.yaml` without a token.

### Who gets in

The option `access` decides. Home Assistant Core gets in without a token at every level, and `health` and `openapi.yaml` are open to everyone who reaches them.

| `access` | Home Assistant | Other apps | Your network, once port 8100 is mapped |
|---|---|---|---|
| `home_assistant` (default) | yes | no | no, port 8100 is closed |
| `token` | yes | with the token | with the token |
| `local` | yes | with the token | without the token from the home network, else with it |

- **Two ports.** Port 8099 is for the app network and cannot be mapped to the host. Port 8100 is the one for your network: map it under **Network** on the app's page, to any free port of the host. Without the mapping your network does not reach the API at any level.
- **Home Assistant** is known on port 8099 by its address in the app network, 172.30.32.1, the host's side of it. The app looks at the connection's own address only, never at a forwarded header. The same address belongs to everything else that runs in the host's network: apps with `host_network` and the operating system itself. Port 8100 trusts no address as Home Assistant's, because Docker hands on some connections from your network (IPv6 ones, for example) from that very address.
- **The token:** clients send `Authorization: Bearer <token>`. With `access` set to `token` and no token set, only Home Assistant gets in, and the log says so. The token stays the same across restarts and never appears in the log; treat it like a password.
- **The home network** (`local`) means a request at port 8100 that
  - comes from a private or link-local address. The app network (`172.30.32.0/23`) does not count: a proxy or tunnel app there would pass on requests from the internet. A connection Docker hands on, such as an IPv6 one, does not count either; use the host's IPv4 address or the token,
  - carries the header `X-Requested-With` (any value), which a web page of another site cannot send, and
  - names the host by an IP address, `homeassistant.local` or `homeassistant`, so a foreign name pointed at it (DNS rebinding) does not count.

  Every device in your network can then start jobs and read, cancel and delete all of them, guests and smart devices included. Prefer `token` wherever the client can send one.
- **Never expose the port to the internet**, neither by port forwarding nor through a proxy: there is no TLS and no rate limit, the token crosses the network in clear text, and behind a proxy in your network every request looks like one from home.

From a computer in your network, with port 8100 mapped to 8100:

```bash
curl -H "Authorization: Bearer <token>" http://192.168.1.10:8100/api/v1/jobs   # access: token or local
curl -H "X-Requested-With: curl" http://192.168.1.10:8100/api/v1/jobs          # access: local
```

Whoever gets in can make the app fetch from the internet, upload files to convert, and read the files of every job.

### What the app refuses to fetch

- **Your home network is out of bounds.** Before yt-dlp runs, the app resolves the link's host and refuses the link when the address part is not a plain `host[:port]`, when the host does not resolve, or when any of its addresses is not public: loopback, private ranges, link-local, the Supervisor's network, and IPv6 addresses that carry one of these (IPv4-mapped and NAT64). While yt-dlp runs, every name it resolves goes through the same check, so a redirect or a page that points to a device in your network ends in an error as well.
- **Only yt-dlp's own downloaders fetch.** A stream that would need ffmpeg, rtmpdump or another program to fetch it (RTMP, RTSP, MMS and other rare protocols) is refused as `unsupported_url`, and an HLS stream that yt-dlp would hand to ffmpeg halfway fails with `download_failed`, because those programs resolve names on their own.
- **No root.** The service runs as a user of its own; only the start, which hands it the data folder, runs as root. An AppArmor profile allows only the capabilities, networks, programs and paths the app uses.
- **ffmpeg, ffprobe and Deno have no network.** They run under an AppArmor profile without network access, ffmpeg reads local files only, and a download that starts as text (a playlist or manifest in place of media) fails as `convert_failed` before ffmpeg sees it.
- **Uploaded files are not trusted.** ffmpeg reads them as audio and video containers only, never as a playlist that names other files, without network and with access to the jobs' files alone. A conversion that takes longer than an hour is ended.
- **`allow_any_site` widens the reach.** yt-dlp's generic extractor tries any public site it is given and follows what it finds there. Leave it off unless you need sites without an extractor, and then give the token only to clients you trust.
- Jobs run with yt-dlp's cache off, without cookies or a login, only with the extractors of yt-dlp's default set (minus the generic one while `allow_any_site` is off). What needs an account stays out of reach. Whether you may copy what you fetch is your business: the terms of the site and the rights of the owner apply.

### Errors

```json
{"error": {"code": "not_available", "message": "Video unavailable. This video is not available"}}
```

yt-dlp's message is shortened to its first line, at most 200 characters, without the `ERROR: [site] id:` prefix. A body that is no JSON object answers `400 invalid_json`, one larger than 64 KiB `413 too_large`. Every endpoint but `health` and `openapi.yaml` answers `401 unauthorized` to a request that `access` does not let in; the message says what is missing.

### `GET /health`

No token needed from anyone. The versions the service runs with; `js_runtime` or `ffmpeg` is `null` when missing.

```json
{"ok": true, "version": "1.0.2", "yt_dlp": "2026.12.12", "js_runtime": "deno 2.9.10", "ffmpeg": "7.1.5-0"}
```

### `POST /info`

What a link holds, without downloading. Body: `{"url": "https://…"}`.

```json
{"id": "abc123", "title": "Evening birdsong in the garden", "duration": 417, "uploader": "Someone", "extractor": "youtube",
 "webpage_url": "https://www.youtube.com/watch?v=abc123", "thumbnail": "https://…", "is_live": false}
```

`duration` is in whole seconds, or `null` when the site does not say. A link to one video of a playlist is that video; a playlist itself is not resolved and answers `unsupported_url`.

| Status | `code` | Meaning |
|---|---|---|
| 400 | `invalid_url` | Not an http or https address (at most 2048 characters), or its address part is no plain `host[:port]` |
| 422 | `unsupported_url` | No extractor for this address, a playlist, a host that does not resolve or is at a non-public address, or a stream only another program could fetch |
| 422 | `not_available` | The site refuses it: unavailable, private, removed, members only, sign-in required, not in your country |
| 422 | `live` | A live event that has not started, or a premiere; a job also fails with it for a live stream (`info` reports one with `is_live: true`) |
| 422 | `extract_failed` | Anything else yt-dlp reports |
| 429 | `busy` | As many links as `max_jobs` are being looked at already |

### `POST /jobs`

Starts a fetch. Body:

| Field | Meaning |
|---|---|
| `url` | The link |
| `kind` | `audio` or `video` |
| `format` | Audio: `m4a` (default), `mp3`, `opus`, `flac`, `wav` or `best`. Video: `mp4` (default), `mkv` or `best` |
| `max_duration` | Optional: seconds. A longer video fails with `too_long` before anything is downloaded, and so does one whose site does not tell its length |

Answers `201 {"id": "…", "state": "queued"}`; `429 busy` while `max_jobs` jobs are running; `507 insufficient_storage` while less than 1 GiB is free on Home Assistant's data partition; `400 invalid_request` names a wrong field, `400 invalid_url` and `422 unsupported_url` mean what they mean for `info`.

Audio takes the best audio stream, preferring one that already has the wanted format, and converts it with ffmpeg where needed; a stream that already has the codec is copied, not re-encoded (AAC into m4a, for example). `best` keeps the stream's own format (m4a, opus, …). Video takes the best video and audio streams, merged into the wanted container; `mp4` prefers mp4 and m4a streams and remuxes without re-encoding, `best` keeps whatever container the merge produces.

```mermaid
sequenceDiagram
    participant C as Client
    participant A as Media Fetcher
    participant S as Site
    C->>A: POST /jobs {url, kind, format}
    A->>A: public address? room on the partition?
    A-->>C: 201 {id, state: queued}
    A->>S: probe, then download (yt-dlp)
    A->>A: convert (ffmpeg, no network)
    loop until done or failed
        C->>A: GET /jobs/{id}
        A-->>C: state, progress
    end
    C->>A: GET /jobs/{id}/file
    A-->>C: the file
    C->>A: DELETE /jobs/{id}
    A-->>C: 204
```

### `POST /files`

Converts a file of your own: the body is the file itself (not a form), what to make of it stands in the address. The upload is written to disk as it arrives, so its size is no matter of memory.

```bash
curl -X POST -H "Authorization: Bearer <token>" -T recording.wav \
  "http://192.168.1.10:8100/api/v1/files?kind=audio&format=mp3&title=Good%20night"
```

| Parameter | Meaning |
|---|---|
| `kind` | `audio` or `video` |
| `format` | Audio: `m4a` (default), `mp3`, `opus`, `flac` or `wav`. Video: `mp4` (default) or `mkv` |
| `title` | Optional: the job's title and the title tag of the new file; without it the file's own stays |
| `max_duration` | Optional: seconds. A longer file fails with `too_long`, and so does one that does not tell its length |

Answers `201 {"id": "…", "state": "queued"}` once the file has arrived; from then on the job is like one for a link: ask `GET /jobs/{id}`, take the file, delete the job. The uploaded file is deleted with the conversion.

- **Audio** takes the first audio stream, of a video too. A stream that already has the wanted codec is copied; else mp3 is encoded at about 190 kbit/s (VBR), m4a (AAC) at 192, opus at 128, wav with 16 bits. Tags are kept, a cover picture is not.
- **Video** changes its container only (for mp4, audio that does not fit becomes AAC). It is never encoded anew, which would keep a small computer busy for hours; a video that does not fit into mp4 fails with `unsupported_file`, `mkv` takes nearly everything. Subtitles come along, as text in the form the container holds; subtitles made of pictures (PGS, VobSub, DVB) stay in an mkv only. Chapters are kept, embedded fonts are not.
- **What it reads:** mp3, m4a, aac, ogg, opus, flac, wav, aiff, wma, mp4, mov, mkv, webm, avi and other common containers. The contents count, not the file's name.
- **Limits:** `max_size_mb` counts for the upload and for the result, and an upload takes one of the `max_jobs` places from its first byte.

| Status | `code` | Meaning |
|---|---|---|
| 400 | `invalid_request`, `empty_file` | A wrong parameter; a body without a file |
| 408 | `stalled` | Nothing arrived for a minute, or the upload took longer than an hour |
| 409 | `cancelled` | The job was deleted while the file arrived |
| 413 | `too_large` | Larger than `max_size_mb` |
| 429 | `busy` | `max_jobs` jobs are running |
| 507 | `insufficient_storage` | Less than 1 GiB would stay free on the data partition |

From an integration in Home Assistant, which needs no token, the file goes out as it is read from disk. Open it the ordinary way: aiohttp then reads it in blocks, while a file from `aiofiles` would go out line by line, which takes minutes for a large one. A session gives up after five minutes unless told otherwise:

```python
with await hass.async_add_executor_job(open, path, "rb") as file:
    async with session.post(
        "http://local-media-fetcher:8099/api/v1/files",
        params={"kind": "audio", "format": "mp3", "title": title},
        data=file,
        timeout=aiohttp.ClientTimeout(total=3600),
    ) as resp:
        resp.raise_for_status()
        job_id = (await resp.json())["id"]
```

`rest_command` cannot send a file.

### `GET /jobs` and `GET /jobs/{id}`

All jobs, oldest first, or one job:

```json
{"id": "3f9a0c1b2d4e5f60", "state": "downloading", "source": "link", "url": "https://…", "kind": "audio", "format": "m4a",
 "title": "Evening birdsong in the garden", "duration": 417, "done_bytes": 120000, "total_bytes": 310000,
 "filename": null, "size": null, "content_type": null, "error": null,
 "created": "2026-11-10T17:05:12Z", "finished": null}
```

`source` is `link` or `file`; a job for an uploaded file has no `url` (`null`).

```mermaid
stateDiagram-v2
    [*] --> queued: a link
    [*] --> uploading: a file
    uploading --> queued
    uploading --> [*]: DELETE or the upload fails
    queued --> probing
    probing --> downloading: a link
    probing --> converting: a file
    downloading --> converting
    converting --> done
    downloading --> done: no conversion needed
    probing --> failed
    downloading --> failed
    converting --> failed
    queued --> cancelled: DELETE
    probing --> cancelled: DELETE
    downloading --> cancelled: DELETE
    converting --> cancelled: DELETE
    done --> [*]: DELETE or keep_minutes over
    failed --> [*]: DELETE or keep_minutes over
    cancelled --> [*]: its thread stopped
```

| `state` | Meaning |
|---|---|
| `uploading` | The file arrives; `done_bytes` and `total_bytes` follow it |
| `queued` | Waiting for a thread |
| `probing` | yt-dlp looks at the link, or ffprobe at the file; `title` and `duration` appear when it is done |
| `downloading` | `done_bytes` and `total_bytes` (or `null` when the size is unknown) follow the download of the current stream |
| `converting` | ffmpeg converts, merges or remuxes |
| `done` | `filename`, `size` and `content_type` are set; the file is ready |
| `failed` | `error` says why: the codes of `info`, plus the ones below |
| `cancelled` | Deleted while running; gone from the list as soon as its thread stopped |

| `error.code` | Meaning |
|---|---|
| `too_long` | Longer than `max_duration`, or of unknown length while `max_duration` is set |
| `too_large` | Larger than `max_size_mb` |
| `insufficient_storage` | Less than 1 GiB was left on the data partition while downloading |
| `download_failed` | The download failed |
| `convert_failed` | The conversion failed, or the download was a playlist or manifest instead of a media file |
| `unsupported_file` | The uploaded file is no audio or video file, lacks the wanted stream, has a title larger than 1 MB, or its video does not fit into mp4 |

A finished job disappears `keep_minutes` after `finished`, its file with it; `GET` then answers `404`.

### `GET /jobs/{id}/file`

The file, with `Content-Type` by its format (`audio/mp4` for m4a, `audio/mpeg`, `audio/ogg` for opus and ogg, `audio/flac`, `audio/wav`, `video/mp4`, `video/x-matroska`; with `best` also `audio/aac`, `video/webm`, `video/quicktime` for mov; anything else `application/octet-stream`), `Content-Length` and `Content-Disposition: attachment; filename="<id>.<ext>"`. Ranges are supported. `409 not_ready` while the job is not done, `404` for an unknown job.

### `DELETE /jobs/{id}`

`204`. A running job is cancelled: the download stops at its next progress step, a running conversion when it ends (that of an uploaded file at once); its files are deleted. A finished job is deleted with its file.

## Example automations

From Home Assistant Core no token is needed. A [`rest_command`](https://www.home-assistant.io/integrations/rest_command/) starts the job and reads its state, the [`downloader`](https://www.home-assistant.io/integrations/downloader/) action saves the file into the downloader's folder. Replace `local-media-fetcher` with your app's host name (its slug with dashes, shown on the app's page).

```yaml
# configuration.yaml
rest_command:
  media_fetcher_start:
    url: http://local-media-fetcher:8099/api/v1/jobs
    method: post
    content_type: application/json
    payload: '{"url": "{{ url }}", "kind": "audio", "format": "mp3", "max_duration": 3600}'
  media_fetcher_job:
    url: "http://local-media-fetcher:8099/api/v1/jobs/{{ id }}"
    method: get
```

```yaml
# A script: fetch a link as mp3 and save it with the downloader
alias: Fetch as mp3
fields:
  url:
    name: Link
    required: true
    selector:
      text:
sequence:
  - action: rest_command.media_fetcher_start
    data:
      url: "{{ url }}"
    response_variable: started
  - if: "{{ started.status != 201 }}"
    then:
      - stop: "The app refused the link"
        error: true
  - repeat:
      sequence:
        - delay: 2
        - action: rest_command.media_fetcher_job
          data:
            id: "{{ started.content.id }}"
          response_variable: job
      until: "{{ job.content.state in ['done', 'failed', 'cancelled'] or repeat.index > 60 }}"
  - if: "{{ job.content.state == 'done' }}"
    then:
      - action: downloader.download_file
        data:
          url: "http://local-media-fetcher:8099/api/v1/jobs/{{ started.content.id }}/file"
          filename: "{{ job.content.filename }}"
    else:
      - stop: "The job failed or did not finish in time; its row on the app's page says why"
        error: true
mode: queued
```

The script waits at most two minutes, which suits audio of ordinary length; the job keeps running in the app regardless and stays on its page.

## Troubleshooting

- **A site fails with `not_available` or `extract_failed`:** set `log_level` to `debug` and fetch again; the log then holds every message of yt-dlp. Sites change often, and yt-dlp follows; check for an update of the app first.
- **The log warns about no JavaScript runtime or no ffmpeg:** the image is incomplete; uninstall the app and install it again, which pulls the image anew (back up its options first).
- **`507 insufficient_storage` or `too_large`:** free space on Home Assistant's data partition (old backups, the recorder database) or raise `max_size_mb`; finished files leave after `keep_minutes`, or at once with `DELETE`.
- **`401 unauthorized`:** the message says what is missing. Another app or a program needs `access` set to `token` (or `local`), a `token`, and sends it as `Authorization: Bearer <token>`. With `local`, a device without the token needs the header `X-Requested-With` and the host's IPv4 address in the link.
- **Connection refused from your network:** map port 8100 under **Network**, and set `access` to `token` with a token set, or to `local`; the log's line *API on port …* names 8100 when it is open.
- **`429 busy`:** as many jobs or `info` requests as `max_jobs` are running; try again later or raise `max_jobs`.

## Known limitations

- Uploaded video is not encoded anew, only put into another container.
- Playlists are not fetched; give the link of one video.
- Live streams are not fetched; `info` reports them with `is_live: true`.
- With `max_duration` set, a link whose site does not tell its length is refused.
- `done_bytes` and `total_bytes` follow one stream at a time: a video download restarts them for its audio stream.
- Cancelling takes effect at yt-dlp's next progress step; a conversion of a fetched link that is already running finishes first, then its files are deleted. When the app stops, it waits at most 5 seconds for running jobs; their files go at the next start.
- yt-dlp needs updates when sites change; the app pins its version and gets a new release when yt-dlp has one worth it.
- The image is large (about 1 GB unpacked): Debian's ffmpeg with its libraries, Deno and yt-dlp.

## Removing the app

Uninstall it under **Settings → Apps → Media Fetcher → Uninstall**. Its files go with its data; nothing of it stays in Home Assistant. Remove the `rest_command` entries and scripts that used it.

## Support

Questions, bugs and ideas: open an issue at https://github.com/n-schilling/ha-app-media-fetcher/issues. Please add the app version, the app log with `log_level` set to `debug` (it then holds yt-dlp's messages) and the kind of link, not the link itself if it is private. Security problems: see [SECURITY.md](https://github.com/n-schilling/ha-app-media-fetcher/blob/main/SECURITY.md).
