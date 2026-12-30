# Changelog

All notable changes to this app are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the app uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.0.2] - 2026-12-30

### Changed

- Deno 2.9.10 (was 2.9.9)

## [1.0.1] - 2026-12-22

### Changed

- A job's title is one line of at most 200 characters, also when it comes from a site or from the uploaded file

### Security

- An uploaded file with a title or other tags of many megabytes no longer fills the memory: of the tags the app reads the title only, and refuses a file whose title is larger than 1 MB as `unsupported_file`

## [1.0.0] - 2026-12-22

The app has proven itself in daily use; from now on the API and the options change incompatibly only with a new major version.

### Before you update

- **You use the API token:** set the new option `access` to `token`. Until then only Home Assistant gets in, and the log says so.
- **You mapped port 8099:** the mapping ends with the update. Map port 8100 under **Network** instead, to 8099 if your clients should keep their address.
- **You turned `trust_home_assistant` off:** the option is gone; Home Assistant always gets in without a token.
- Only Home Assistant uses the API, as with Storybox Plus: nothing to do.

### Added

- Convert files of your own: `POST /api/v1/files` takes an audio or video file and makes m4a, mp3, opus, flac or wav of it, or puts a video into mp4 or mkv. *Convert a file* on the page does the same
- Jobs have a `source`: `link` or `file`
- The option `access` says who may use the API besides Home Assistant: nobody (`home_assistant`, the default), whoever sends the token (`token`), or in addition every device in the home network without a token (`local`)
- Port 8100 for your network. It is closed while `access` is `home_assistant`

### Changed

- A job's `url` is `null` when it converts an uploaded file, and a new state `uploading` comes before `queued`; jobs for links are as before
- Port 8099 is for the app network only and can no longer be mapped to the host
- The page shows who may use the API and whether a token is set

### Removed

- The option `trust_home_assistant`

### Security

- With port 8099 mapped, a device in the network could use the API without the token over IPv6 on systems whose app network has no IPv6: Docker hands such connections on from the address the app knows Home Assistant by. The new port 8100 trusts no address as Home Assistant's. Without a mapped port, the default, nobody was affected

## [0.7.4] - 2026-12-22

### Fixed

- A new job whose `kind` is a list or an object is refused with `400 invalid_request`, on the API and on the page, instead of failing with an internal server error

## [0.7.3] - 2026-12-21

### Changed

- yt-dlp 2026.12.12 (was 2026.12.6)
- Updated Python packages yt-dlp depends on: certifi 2026.11.20, charset-normalizer 3.5.3, idna 3.22, multidict 7.3.0, urllib3 2.8.1
- The page names the option "Allow any site" in German as the settings do: „Beliebige Seiten erlauben“
- The option descriptions say that "Concurrent jobs" also limits the links looked at at the same time, that everything is deleted when the app starts, and that without a token and with "Trust Home Assistant" off nobody gets in
- The API definition (`openapi.yaml`) lists every content type a file is served with (`audio/aac` and `video/quicktime` as well) and the `413` answer to a body larger than 64 KiB

## [0.7.2] - 2026-12-19

### Changed

- yt-dlp 2026.12.6 (was 2026.11.23) with yt-dlp-ejs 0.9.0 (was 0.8.0)
- Deno 2.9.9 (was 2.9.8)

## [0.7.1] - 2026-12-02

### Security

- The page uses `X-Forwarded-Prefix` only when it is exactly an ingress path (`/api/hassio_ingress/<token>`); the check before also let a value like `//host` through, which would have made the page's links point to another host. Only Home Assistant's ingress proxy reaches the page and sets this header itself, so this was not open to anyone else

### Changed

- The example answer of `GET /health` in the documentation shows current versions

## [0.7.0] - 2026-12-02

### Changed

- Requires Home Assistant 2026.12 or later
- The page takes its ingress path from the `X-Forwarded-Prefix` header, which Home Assistant's ingress proxy sends since 2026.12, and no longer from `X-Ingress-Path`, which Home Assistant has deprecated and drops in 2027.12

## [0.6.2] - 2026-11-28

### Changed

- Home Assistant's Debian base image trixie-2026.11.1 (was trixie-2026.11.0)

## [0.6.1] - 2026-11-27

### Changed

- yt-dlp 2026.11.23 (was 2026.10.26), with the fixes for sites that changed since

## [0.6.0] - 2026-11-17

### Changed

- The page looks like Home Assistant's own pages and the integrations' pages: on a phone without Home Assistant's extra bar, with the menu button and clear of the notch. On a phone (Home Assistant's narrow, below 870 px) the menu button at the left of the header opens Home Assistant's sidebar, the header starts at the top of the screen and grows by the notch, and the page keeps clear of the home bar; on a wide screen the header is as before, the app's icon and name. The page has one view, so there are no tabs and no bar at the bottom. The frame comes from the script shared by all apps, `ha-frame.js`, inline in the page's one script under its nonce, and the shared stylesheet `ha.css` is the current copy
- The Page check plays Home Assistant's part of the frame and checks it on a wide screen and on a phone with and without a notch: kiosk mode only on the phone, the insets handled by the page, the header's height, the menu button

## [0.5.3] - 2026-11-17

### Security

- Every answer of the app, the page, its data, the API and errors alike, carries the security headers of the shared app standard: `Referrer-Policy: no-referrer`, so the ingress path with its token never leaves Home Assistant as a referrer; `Cache-Control: no-store` for everything but the icon; and a content security policy that loads, runs and lets frame nothing but Home Assistant also on answers other than the page. The page's own policy no longer allows stylesheets from the app or `data:` images, which it does not use
- The Page check reads these headers on the page answers it opens; a unit test checks them on every kind of answer

## [0.5.2] - 2026-11-17

### Changed

- The page's header follows the shared app standard: the stylesheet `ha.css` is the current copy shared by all the author's apps (header icon `img.brand`, view tabs and the bottom bar on a phone), and the page drops its own rule for the icon. It looks as before
- The card with the options the app runs with is called *Options in use* / *Aktive Optionen* instead of *Settings* / *Einstellungen*, so it is not taken for the gear in the header, which opens the options in Home Assistant
- The Page check compares the name in the header with `name` in `config.yaml`, checks that the icon stands left of the name, that icon, name and buttons stay within the header on a phone, that there is no bottom bar, and that refresh moves the stamp

## [0.5.1] - 2026-11-14

### Changed

- Home Assistant pulls the app's image from the GitHub Container Registry (`ghcr.io/n-schilling/{arch}-media-fetcher`) instead of building it on your machine: installing and updating are faster, and a backup of the app no longer contains the image (about 300 MB), only its data. The release workflow builds the image for both architectures and pushes it before it tags the version. Restoring a backup pulls the image of the backed-up version, so it needs the registry

## [0.5.0] - 2026-11-11

### Changed

- The page's header starts with the app's icon, the one of the app store, left of the name, like on the pages of all of these apps and integrations. The app serves the icon itself as `icon.png` next to the page, so it needs no new permission. The page has one view, so there are no tabs
- The page check also checks that the icon loads and sits in the row of the name

## [0.4.1] - 2026-11-11

### Changed

- The page speaks the language of Home Assistant's interface, German or English, no longer English only: it reads the user's language from Home Assistant around its frame, keeps it in a cookie for the app's ingress path and reloads once when it changes. Without that cookie it follows the browser
- CI builds and tests aarch64 natively on an arm64 runner instead of emulating it, the AppArmor test included, and no longer runs a second time on `main`: the release workflow starts on the push to `main` and checks that CI passed for that commit before it tags

## [0.4.0] - 2026-11-11

### Added

- The page's header is the same as on the author's other apps: the time its data were read (*As of …*, updated with the list), a refresh button and the gear to the app's options

### Fixed

- The page's update every 10 seconds no longer reports a content security policy violation in the browser's console

## [0.3.1] - 2026-11-11

### Security

- The service no longer runs as root, but as a user of its own, to which the app hands its data folder on start
- A narrower AppArmor profile: only the capabilities, networks, programs and paths the app uses, tested on a real installation; ffmpeg, ffprobe and Deno keep running without network

## [0.3.0] - 2026-11-10

### Added

- Option `trust_home_assistant` (default on): off, Home Assistant Core needs the token like every other client, and nobody gets into the API without a token
- Option `max_size_mb` (default 2000): a job fails with `too_large` when the site announces a larger file, the download grows past it, or a conversion would make the file larger (ffmpeg stops writing at the limit)
- No job starts, and running ones stop, while less than 1 GiB is free on Home Assistant's data partition: `507 insufficient_storage` when starting, `insufficient_storage` as a job's error
- The web page shows the app's version at the bottom and follows Home Assistant's look with the stylesheet all apps of this author share; on a phone each job is one block
- `POST /info` answers `429 busy` while as many links as `max_jobs` are being looked at
- Requires Home Assistant 2026.11 or later

### Changed

- `max_duration` also refuses a link whose site does not tell its length (`too_long`), instead of letting it through
- ffmpeg, ffprobe and Deno run under an AppArmor child profile without network, and ffmpeg reads local files only; a download that starts as text (a playlist or manifest in place of media) fails as `convert_failed` before ffmpeg sees it
- Addresses in the NAT64 prefix `64:ff9b::/96` count as the IPv4 address they carry, so they cannot reach the home network
- Files are served with the content type of the fixed format table only (else `application/octet-stream`), every answer carries `X-Content-Type-Options: nosniff`, and the page a content security policy
- A download named after a title beyond ASCII gets an ASCII `filename` and the full title in `filename*`
- The app stops within 5 seconds, also while a conversion runs
- The base image is Home Assistant's `base-debian` of 2026.11, pinned by digest; Python packages are pinned with hashes

### Fixed

- Starting a job no longer waits behind slow `info` requests
- Removing a job in the moment it finishes no longer answers 204 and keeps it
- A token with characters beyond ASCII no longer causes a 500
- Deleting and expiring large files no longer blocks the API

## [0.2.0] - 2026-11-07

### Changed

- Home Assistant Core needs no token: requests from its address in the app network (172.30.32.1, the host's side of it) pass without one. Every other client still needs the token from the `token` option; with the option empty there is no token at all, and the API answers Home Assistant alone
- The `token` option is thereby for other clients only; the random token per start is gone with the discovery it was announced through

### Removed

- Discovery through the Supervisor. Home Assistant took the service name for an integration domain and logged "Cannot find integration media_fetcher" at every start of the app; the Supervisor accepts only service names fixed in the app's config, and only Home Assistant Core may read the messages, so no other app could have used them. An integration finds the app through the Supervisor's list of installed apps instead, and the app no longer asks for the Supervisor API (`hassio_api`). A message that 0.1.0 left in the Supervisor stays until the app is uninstalled, and Home Assistant logs the line above once more at each of its own starts until then

## [0.1.0] - 2026-11-06

### Added

- HTTP API under `/api/v1` on port 8099 in Home Assistant's app network: `health`, `info` for what a link holds, and jobs that fetch audio (m4a, mp3, opus, flac, wav or best) or video (mp4, mkv or best) from any link yt-dlp has an extractor for, with progress, a size limit by duration, a file download and cancelling
- yt-dlp with Deno as its JavaScript runtime, so sites that require it work, and ffmpeg for conversions
- Bearer token: a random one per start, announced to Home Assistant through the Supervisor's discovery, or a fixed one from the options
- Options `max_jobs`, `keep_minutes`, `allow_any_site` and `log_level`; the generic extractor stays off unless `allow_any_site` is on, and links to non-public addresses (the home network, Home Assistant, the Supervisor) are refused, both before yt-dlp runs and for every name it resolves while it runs
- A web page behind ingress (administrators only): a form that fetches a link in the chosen format with a download link for the file, the jobs with their progress and a cancel or remove button, the versions and settings in use, and a download of the API definition
- The API is described in `openapi.yaml` (OpenAPI 3.1), served at `/api/v1/openapi.yaml` without a token
- Streams that only ffmpeg, rtmpdump or another program could fetch are refused; yt-dlp downloads with its own downloaders only, and Deno runs without network access
