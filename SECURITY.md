# Security policy

`dlc` runs yt-dlp in-process and writes the files yt-dlp downloads, so its own attack surface is
small: an authenticated queue, a URL guard, and a SQLite store. It is meant to sit behind TLS on a
private network, not on the open internet.

Please report a problem privately, by opening a [security
advisory](https://github.com/rpmalouin/dlc/security/advisories/new) on this repository rather than a
public issue. Include the version (`dlc --version`), the exact command or HTTP request, and what you
expected to happen.

Two things are worth knowing before you report:

- **Defects in the download engine belong upstream**, at
  [yt-dlp](https://github.com/yt-dlp/yt-dlp/security). This project pins the engine version and does
  not carry patches to it.
- **`DLC_ALLOW_PRIVATE=1` disables the URL guard** (loopback and RFC1918 targets become fetchable).
  A report that depends on that switch being on is a configuration choice, not a vulnerability.

Supported: the latest tagged release on `main`. This is a personal project maintained in spare time;
fixes land when they land.
