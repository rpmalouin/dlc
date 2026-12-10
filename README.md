# dlc

A download queue over [yt-dlp](https://github.com/yt-dlp/yt-dlp), with a CLI and a web page reading
**one** job store — so the status a terminal prints and the status a browser renders are the same
numbers, not two guesses at the engine's state.

```
dlc add <url> [--audio flac] [--no-playlist] [--json]   queue a job
dlc ls [--state active] [--limit 20] [--json]           list jobs
dlc status <id> [--json]                                one job
dlc watch <id>...                                       follow until terminal
dlc cancel <id>...                                      cancel
dlc serve [--host H] [--port P]                         run the daemon and the web UI
```

## How it works

- **One writer.** `dlc serve` owns the queue and is the only process that writes the SQLite
  database. The CLI sends commands over a unix socket (`$DLC_STATE_DIR/dlc.sock`) and opens the
  database read-only for `ls`/`status`/`watch`. That invariant is what makes "status" mean the same
  thing in both front ends.
- **The engine's own events.** Progress comes from yt-dlp's `progress_hooks` and
  `postprocessor_hooks`, translated into job states — not parsed out of a log. Cancellation raises
  `DownloadCancelled` from a hook, which is how yt-dlp itself aborts a transfer.
- **Honest numbers.** Percentage is computed from `total_bytes`/`total_bytes_estimate`, falls back to
  `fragment_index`/`fragment_count` for HLS, and is `null` when the downloader reports neither
  (external downloaders do). The UI says "no progress data" rather than drawing 0 %.
- **Jobs survive a restart.** A job that was mid-flight becomes `failed` with *interrupted by a
  restart*; it is not silently resumed. A finished job with no output file means the download archive
  already had it, and the detail line says so.
- **A playlist is one job**, and the status line names the item: `22/1471 MoveFiles <title>`.

## Configuration

| variable | default | notes |
| --- | --- | --- |
| `DLC_STATE_DIR` | `/data` | database, control socket, download archive |
| `DLC_OUTPUT_DIR` | `/out` | where finished files land |
| `DLC_OUTPUT_TEMPLATE` | `<out>/%(title).200s [%(id)s].%(ext)s` | |
| `DLC_AUTH_USER` / `DLC_AUTH_PASSWORD` | — | **required to serve**; `dlc serve` refuses without them |
| `DLC_ALLOW_NO_AUTH` | `0` | explicit opt-out, for a genuinely private socket |
| `DLC_MAX_CONCURRENT` | `3` | worker threads; `0` or negative is a configuration error |
| `DLC_MAX_FILESIZE` | unset | per-file cap in bytes |
| `DLC_MAX_PLAYLIST_ITEMS` | unset | caps a playlist expansion |
| `DLC_PLAYLIST` | `true` | default for a URL that names a list |
| `DLC_AUDIO_FORMAT` / `DLC_AUDIO_QUALITY` | unset / `192` | `mp3`, `flac`, `m4a`, … |
| `DLC_RETRY_TRANSIENT` / `DLC_RETRY_DELAY` | `3` / `5` | retries for 403/429/5xx; `0` really disables |
| `DLC_ALLOW_PRIVATE` | `0` | `1` permits loopback/RFC1918 targets (testing only) |
| `DLC_URL_HOSTS` | unset | comma-separated allowlist of hosts |
| `DLC_HOST` / `DLC_PORT` | `127.0.0.1` / `8080` | inside a container use `0.0.0.0`; the publish decides exposure |

An empty or malformed value is a startup error, never a silent default.

## Security properties

- Basic auth wraps the whole ASGI app with a constant-time compare, and the app **refuses to start**
  without a credential pair.
- The URL guard accepts `http`/`https` only, rejects line breaks, and rejects private, loopback,
  link-local and multicast targets unless `DLC_ALLOW_PRIVATE=1`.
- The queue POST rejects a cross-origin request (Basic credentials are ambient, so CSRF matters).
- The container image runs unprivileged, drops all capabilities, keeps a read-only root filesystem
  with tmpfs for `/tmp` and the yt-dlp cache, and pins its base image by digest.

If you expose this beyond your own machine, terminate TLS in front of it and keep the container
published on loopback only.

## Run it

```sh
docker build -t dlc .
docker run -d --name dlc -p 127.0.0.1:8084:8080 \
  -e DLC_AUTH_USER=you -e DLC_AUTH_PASSWORD='change_me' \
  -e DLC_HOST=0.0.0.0 \
  -v dlc-state:/data -v /srv/downloads:/out \
  dlc
docker exec -it dlc dlc add "https://…"
```

Or locally, for development:

```sh
python -m pytest -q     # offline: loopback fixtures, no network
ruff check .
dlc serve               # needs DLC_STATE_DIR writable and a credential pair
```

The tests use the yt-dlp installed in your environment, or a checkout you point at explicitly:

```sh
YTDLP_SRC=/path/to/yt-dlp-checkout python -m pytest -q
```

## License

MIT. The queue-and-web shape descends from
[manbearwiz/youtube-dl-server](https://github.com/manbearwiz/youtube-dl-server), so that work's
notice travels with this one: see `LICENSE`.
