# urlfckr

Recursive crawler that discovers URLs and subdomains from the links of a website.

## How it works

It takes URLs written in HTML tag attributes, plus absolute URLs inside inline `<script>` tags when they are passed to an API that takes a URL (`URL`, `Request`, `fetch`, `XMLHttpRequest.open`, `WebSocket`, `EventSource`, `Worker`, `sendBeacon`, `open`, `location`, `.src`, `.href`, `import`). CSS, comments, external scripts and text are not parsed.

| Attributes | Tags |
|---|---|
| `href` | `a`, `area`, `base`, `link`, `image`, `use` |
| `src` | `audio`, `embed`, `frame`, `iframe`, `img`, `input`, `script`, `source`, `track`, `video` |
| `action`, `formaction` | `form`, `button`, `input` |
| `data`, `poster`, `cite` | `object`, `video`, `blockquote`, `q`, `del`, `ins` |
| `srcset`, `imagesrcset` | `img`, `source`, `link` (comma separated) |
| `ping` | `a`, `area` (space separated) |
| `content` | `meta http-equiv="refresh"` |
| Obsolete | `background`, `longdesc`, `manifest` |

Redirects are followed. Relative URLs are resolved against `<base>` or the current page, and only HTTP and HTTPS are kept.

Every parent directory of a discovered URL is requested too: for `/upload/files/a.jpg` it also tries `/upload/files/`, `/upload/` and `/`. Server-generated directory listings are reported.

Forms are not submitted. The target of a POST form is checked with a plain GET and only listed if it exists. URLs that look like they log out or delete data are not requested.

## Installation

```bash
pipx install git+https://github.com/estebanzarate/urlfckr
```

## Usage

```bash
urlfckr -u https://example.com
urlfckr -l scope.txt
urlfckr -u https://example.com -o acme --html --pdf
urlfckr --view acme_report.html
```

To be able to resume a scan:

```bash
urlfckr -u https://example.com --session acme --html
urlfckr --session acme.txt
```

The session stores the progress and the options `-d`, `-m`, `-w`, `-r`, `-t`, `-a`, `-k`, `-nd`, `--html` and `--pdf`. Headers are not stored: pass `-H` or `-hf` again.

`Ctrl+C` stops the scan and shows the summary.

| Option | Description | Default |
|---|---|---|
| `-u` | Target URL | |
| `-l` | Scope file | |
| `-d` | Maximum depth (0 = unlimited) | 0 |
| `-m` | Maximum requested URLs (0 = unlimited) | 0 |
| `-w` | Concurrent requests | 5 |
| `-r` | Seconds between requests | 0.2 |
| `-t` | Request timeout | 10 |
| `-a` | User-Agent | urlfckr/3.6 |
| `-H` | Header `Name: Value` | |
| `-hf` | Header file | |
| `-k` | Skip TLS certificate verification | |
| `--html [FILE]` | HTML report with site map and responses | `report.html` |
| `--pdf [FILE]` | List of PDF URLs | `pdfs.txt` |
| `--view [FILE]` | Open a report with file actions | `report.html` |
| `--session [FILE]` | Save and resume progress | `session.txt` |
| `-o` | Prefix for file names | |
| `-nd` | Do not resolve subdomains in DNS | |

Files are only created when requested. The `.html` and `.txt` extensions are added if missing.

## Headers

With `-u` they are sent to that host only. With `-l` they are sent to every host in scope.

## Report

The site map shows every URL, including images and PDFs, with filters for images, PDFs and directory listings. Selecting a URL shows its response. Arrow keys move, expand and collapse; `Enter` opens the site; `+`, `-` and `0` change the text size.

Each URL shows where it was found, and selecting that source highlights the value in its response. Paths are shown decoded (`/información`), while requests use the encoded form.

The findings panel lists results by category, with an **All entries** view (every file, repeats included) and a **Unique** view with checkboxes to pick what goes into the saved `.txt` (all selected by default).

Opened as a file, the report previews images directly from the target. Opened with `--view`, it is served on `127.0.0.1` and can also read the metadata of images and PDFs, download them to `<report>_files/` and delete those downloads. **Analyze** reads the metadata of every image or PDF, can be paused or stopped, and keeps its progress in `<report>_analysis.json`. **Findings** lists possible users, software, comments and GPS coordinates. Pass `-H`, `-hf` or `-k` to `--view` if the files need them.

Responses are only saved while `--html` is active. Reports, sessions and downloads may contain sensitive data.

## Scope file

```
https://app.example.com/login
*.example.org
!blog.example.org
```

A URL or host allows only that host. `*.domain` allows its subdomains. `!` excludes.
