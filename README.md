# Media Fetcher app for Home Assistant

[![License: Apache 2.0](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](LICENSE)
![Home Assistant app](https://img.shields.io/badge/Home%20Assistant-app-41BDF5?logo=homeassistant&logoColor=white)
![Supports aarch64](https://img.shields.io/badge/aarch64-yes-green.svg)
![Supports amd64](https://img.shields.io/badge/amd64-yes-green.svg)

A Home Assistant app that fetches audio or video from links [yt-dlp](https://github.com/yt-dlp/yt-dlp) understands, converts files of your own, and serves the result over a small HTTP API in Home Assistant's app network, for integrations, scripts and automations. It brings [Deno](https://deno.com/) as yt-dlp's JavaScript runtime, which many sites require today and which Home Assistant's own images lack, and ffmpeg for conversions to m4a, mp3, opus, flac, wav, mp4 or mkv. Its page in Home Assistant fetches a link or converts a file by hand and lists the jobs with a download link for each file.

Requires Home Assistant 2026.12 or later.

## Screenshots

The page looks like Home Assistant's own settings, follows the theme in use and speaks the language of Home Assistant's interface (German or English). The jobs on these pictures are made up.

<img src="docs/screenshots/page.png" alt="The page: a form to fetch a link and one to convert a file, the jobs with state, title, format and download link, the versions and the options in use" width="700">

<img src="docs/screenshots/phone-dark.png" alt="The page on a phone in dark mode, with the menu button in the header, one block per job" width="260">

## Overview

```mermaid
flowchart LR
    core["Home Assistant Core<br/>integrations, automations"] -- "HTTP API, no token" --> api
    clients["Other apps, programs<br/>in your network"] -. "HTTP API, as the option<br/>access allows" .-> api
    admin(["Administrator"]) -- "page, through ingress" --> page
    subgraph app["Media Fetcher"]
        api["API on port 8099,<br/>8100 for your network"] --> jobs["Jobs<br/>max_jobs at a time"]
        page["Web page"] --> jobs
        jobs --> ytdlp["yt-dlp + Deno<br/>public addresses only"]
        ytdlp --> ffmpeg["ffmpeg<br/>no network"]
        ffmpeg --> files[("Files in /data<br/>for keep_minutes")]
    end
    sites["Sites on the internet"] --> ytdlp
    files -- "GET /jobs/{id}/file" --> core
    files -- "Download link" --> admin
```

A client asks what a link holds (`info`) or starts a job; yt-dlp fetches the media from the site, ffmpeg converts it, and the file waits in the app's data for `keep_minutes`, until the client picks it up or deletes it. An uploaded file takes the same way without yt-dlp. Links to your own network are refused, files are limited by `max_size_mb` and by the free space of Home Assistant's data partition. The [documentation](media_fetcher/DOCS.md) has the options, the API with the job states, examples and limitations; changes are in the [changelog](media_fetcher/CHANGELOG.md).

## Installation

1. Add the repository to your Home Assistant instance:

   [![Add the repository to My Home Assistant](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fn-schilling%2Fha-app-media-fetcher)

   Or add it manually: **Settings → Apps → Install app → ⋮ → Repositories**, then paste:

   ```text
   https://github.com/n-schilling/ha-app-media-fetcher
   ```

2. Install **Media Fetcher**, review the options and start it. The Supervisor pulls the image from the GitHub Container Registry (about 300 MB to download).

## Development

The service is a Python package in [`media_fetcher/rootfs/usr/lib/media_fetcher`](media_fetcher/rootfs/usr/lib/media_fetcher): `api.py` (aiohttp, the page), `jobs.py` (threads, files, cleanup), `fetcher.py` (yt-dlp options, limits and error mapping), `convert.py` (uploaded files, ffmpeg). The page's look comes from the stylesheet shared by these apps, [`ha.css`](media_fetcher/rootfs/usr/local/share/ha-app/ha.css), its language from the script shared by them, [`ha-lang.js`](media_fetcher/rootfs/usr/local/share/ha-app/ha-lang.js), and its place in Home Assistant's frame (narrow, a phone's notch, the menu button) from [`ha-frame.js`](media_fetcher/rootfs/usr/local/share/ha-app/ha-frame.js); all three stay identical in every app. The tests replace `yt_dlp.YoutubeDL` with a fake and need no network. Set up both Pythons the CI tests with (3.13 is the image's) and run every check:

```bash
uv venv -p 3.13 .venv && uv pip install -p .venv --require-hashes -r media_fetcher/requirements.txt && uv pip install -p .venv -r requirements_test.txt
uv venv -p 3.14 .venv-314 && uv pip install -p .venv-314 --require-hashes -r media_fetcher/requirements.txt && uv pip install -p .venv-314 -r requirements_test.txt
scripts/check.sh
```

`scripts/check.sh` runs what CI runs: changelog, shellcheck, the links of the README and the documents, ruff, strict typing (mypy, `mypy.ini`, over the app's own code with the image's packages under Python 3.13), the tests with coverage on both Pythons (the images among them: PNG without metadata, every screenshot shown) and, with Docker, the image build with its start checks; on top the Page check, which is not part of CI (`--no-image` skips the image and the Page check). The app linter and the AppArmor test (`tests/apparmor.sh`, which needs a kernel with AppArmor) run in CI only. Run `scripts/check.sh` before a release that changes the page.

The packages are pinned with hashes; after changing `media_fetcher/requirements.in`:

```bash
cd media_fetcher && uv pip compile requirements.in --generate-hashes --universal --python-version 3.13 -o requirements.txt
```

The Page check (the step "Page" of `scripts/check.sh`) starts the built image with made-up jobs ([`scripts/page/demo.py`](scripts/page/demo.py)) in a throwaway container, puts a stand-in for Home Assistant's ingress proxy in front of it at the proxy's address ([`scripts/page/ingress.py`](scripts/page/ingress.py)) and opens the page in a headless browser: the header as Home Assistant's own pages draw it (the menu button first, shown on a phone; icon left of the name, the name as in `config.yaml`, all within the header, no tabs or bottom bar, stamp, refresh, settings link with `target="_top"` and the slug), Home Assistant's part of the frame (the stand-in plays it: no kiosk mode on a wide screen; on a phone with a notch and a home bar kiosk mode, no bar of Home Assistant above the app, the header from the top and 56 px plus the notch, the version line clear of the home bar, the menu button opening the sidebar, kiosk mode off and on again across the width), the version line, no console errors or content security policy violations, light, dark and phone width, and that refresh moves the stamp, the self-update, removing a job, uploading and converting a file, the gear inside Home Assistant's frame, and that the page follows Home Assistant's language (German, English, French) over the browser's, with one reload. The same script takes the screenshots in `docs/screenshots`:

```bash
docker build --build-arg BUILD_VERSION="$(sed -n 's/^version: "\(.*\)"$/\1/p' media_fetcher/config.yaml)" -t media-fetcher:check media_fetcher
uv run --with playwright==1.66.1 python scripts/screenshots.py --image media-fetcher:check
```

A local image for a real run, with a fixed token:

```bash
docker build --build-arg BUILD_VERSION=dev -t media-fetcher:dev media_fetcher
mkdir -p /tmp/mf && echo '{"access": "token", "token": "dev-token", "max_jobs": 2, "keep_minutes": 60, "max_size_mb": 2000, "allow_any_site": false, "log_level": "debug"}' > /tmp/mf/options.json
docker run --rm -p 8100:8100 -v /tmp/mf:/data media-fetcher:dev
```

Releases: work on `dev`, raise `version` in `media_fetcher/config.yaml` and add its section to the changelog. CI runs on `dev` (amd64 and aarch64 each on a runner of its own kind); once it is green, push that commit to `main`. CI does not run again there: the release workflow checks that CI passed for the commit, then tags the version and publishes the release with that section.

## Support

Questions, bugs and ideas: [open an issue](https://github.com/n-schilling/ha-app-media-fetcher/issues/new/choose) in this repository. Security problems: see [SECURITY.md](SECURITY.md).

## License

[Apache License 2.0](LICENSE)
