#!/usr/bin/env python3
"""Open a Markdown file in a local browser page that redraws when the file changes."""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import subprocess
import tempfile
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HOST = "127.0.0.1"
PORT = int(os.environ.get("MDVIEW_PORT", "47321"))
ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"
VENDOR = STATIC / "vendor"
STATE = Path(os.environ.get("MDVIEW_STATE") or Path.home() / ".local" / "share" / "mdview")
VENDORS = {
    "marked.min.js": "https://cdn.jsdelivr.net/npm/marked@15.0.12/marked.min.js",
    "mermaid.min.js": "https://cdn.jsdelivr.net/npm/mermaid@12.3.0/dist/mermaid.min.js",
    "purify.min.js": "https://cdn.jsdelivr.net/npm/dompurify@3.5.0/dist/purify.min.js",
}
VENDOR_SHA256 = {
    "marked.min.js": "3e7e7d7feb3e5d58cb6c804f68ab5c24cc7e5eb6270fd6e5cbb9124739217d0c",
    "mermaid.min.js": "336df803d87a38b70a01e736e666c8f7601d2ce42f5e47c8fafe5d721074b9a3",
    "purify.min.js": "f69a46022ab1f53e969c8ebbca98172c8995785a9b3be72ea4a12d25b1a1bf67",
}
ROOTS = STATE / "roots"
STATE_FILE = STATE / "state.json"
RECENT_MAX = 20
LOCK = threading.Lock()
ALLOWED_HOSTS = {f"{HOST}:{PORT}", f"localhost:{PORT}"}
ALLOWED_ORIGINS = {f"http://{HOST}:{PORT}", f"http://localhost:{PORT}"}
SKIP_NAMES = {
    ".git",
    "node_modules",
    "__pycache__",
    ".next",
    "dist",
    "build",
    ".venv",
    "venv",
    "coverage",
    ".turbo",
}
MARKDOWN = {".md", ".markdown"}
TYPES = {
    ".css": "text/css; charset=utf-8",
    ".gif": "image/gif",
    ".html": "text/html; charset=utf-8",
    ".jpeg": "image/jpeg",
    ".jpg": "image/jpeg",
    ".js": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".markdown": "text/markdown; charset=utf-8",
    ".md": "text/markdown; charset=utf-8",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".txt": "text/plain; charset=utf-8",
    ".webp": "image/webp",
}


def _pretty(path: Path) -> str:
    home = Path.home().resolve()
    try:
        relative = path.resolve().relative_to(home)
    except ValueError:
        return str(path)
    text = relative.as_posix()
    return "~" if text == "." else f"~/{text}"


def _parent(directory: Path) -> str | None:
    parent = directory.parent
    if parent == directory or directory == Path.home().resolve():
        return None
    if parent in {Path("/"), Path("/Users"), Path("/private")}:
        return None
    return str(parent)


def _project_root(start: Path) -> Path:
    current = start.resolve()
    if current.is_file():
        current = current.parent
    origin = current
    home = Path.home().resolve()
    while True:
        if (current / ".git").exists():
            return current
        if current == home or current.parent == current:
            return origin
        current = current.parent


def _chain(directory: Path, root: Path) -> list[Path]:
    directory = directory.resolve()
    root = root.resolve()
    if directory != root and root not in directory.parents:
        return [root]
    chain = []
    current = directory
    while True:
        chain.append(current)
        if current == root or current.parent == current:
            break
        current = current.parent
    chain.reverse()
    return chain


def _contains_markdown(directory: Path, max_depth: int = 6) -> bool:
    try:
        for dirpath, dirnames, filenames in os.walk(directory):
            dirnames[:] = [
                name for name in dirnames if not name.startswith(".") and name not in SKIP_NAMES
            ]
            if len(Path(dirpath).relative_to(directory).parts) >= max_depth:
                dirnames[:] = []
            for name in filenames:
                if name.startswith("."):
                    continue
                if Path(name).suffix.lower() in MARKDOWN:
                    return True
    except OSError:
        return False
    return False


def _list_dir(directory: Path) -> list[dict]:
    entries = []
    try:
        children = list(directory.iterdir())
    except OSError:
        return entries
    for child in children:
        name = child.name
        if name.startswith(".") or name in SKIP_NAMES:
            continue
        try:
            if child.is_dir():
                if _contains_markdown(child):
                    entries.append({"name": name, "path": str(child.resolve()), "kind": "dir"})
            elif child.is_file() and child.suffix.lower() in MARKDOWN:
                entries.append({"name": name, "path": str(child.resolve()), "kind": "file"})
        except OSError:
            continue
    entries.sort(key=lambda entry: (entry["kind"] != "dir", entry["name"].casefold()))
    return entries


def page_url(path: Path | None) -> str:
    if path is None:
        return f"http://{HOST}:{PORT}/"
    quoted = urllib.parse.quote(str(path), safe="/")
    return f"http://{HOST}:{PORT}/?path={quoted}"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _vendor_ok(path: Path, digest: str) -> bool:
    return path.is_file() and path.stat().st_size > 0 and hmac.compare_digest(_sha256(path), digest)


def ensure_vendor() -> None:
    VENDOR.mkdir(parents=True, exist_ok=True)
    for name, url in VENDORS.items():
        target = VENDOR / name
        digest = VENDOR_SHA256[name]
        if _vendor_ok(target, digest):
            continue
        try:
            urllib.request.urlretrieve(url, target)
        except Exception as error:
            raise SystemExit(f"mdview: could not download {name}: {error}") from error
        if not _vendor_ok(target, digest):
            target.unlink(missing_ok=True)
            raise SystemExit(f"mdview: {name} failed the SHA-256 check")


def allow_root(root: Path) -> None:
    STATE.mkdir(parents=True, exist_ok=True)
    resolved = str(root.resolve())
    current = []
    if ROOTS.is_file():
        current = [line.strip() for line in ROOTS.read_text(encoding="utf-8").splitlines() if line.strip()]
    if resolved not in current:
        current.append(resolved)
        ROOTS.write_text("\n".join(current) + "\n", encoding="utf-8")
    os.chmod(ROOTS, 0o600)


def _allowed_roots() -> list[Path]:
    if not ROOTS.is_file():
        return []
    roots = []
    for line in ROOTS.read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if not text:
            continue
        try:
            resolved = Path(text).resolve(strict=True)
        except FileNotFoundError:
            continue
        if resolved.is_dir():
            roots.append(resolved)
    return roots


def _inside(path: Path) -> bool:
    for root in _allowed_roots():
        if path == root or path.is_relative_to(root):
            return True
    return False


def _load() -> dict:
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    bookmarks = [p for p in data.get("bookmarks", []) if isinstance(p, str)]
    recent = [r for r in data.get("recent", []) if isinstance(r, dict) and isinstance(r.get("path"), str)]
    return {"bookmarks": bookmarks, "recent": recent}


def _save(data: dict) -> None:
    STATE.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=STATE, prefix="state.")
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=1)
    os.chmod(tmp, 0o600)
    os.replace(tmp, STATE_FILE)


def add_recent(path: Path) -> None:
    with LOCK:
        data = _load()
        text = str(path.resolve())
        entry = {"path": text, "time": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
        data["recent"] = ([entry] + [r for r in data["recent"] if r["path"] != text])[:RECENT_MAX]
        _save(data)


def toggle_bookmark(path: Path, want: bool | None = None) -> bool:
    with LOCK:
        data = _load()
        text = str(path.resolve())
        on = text not in data["bookmarks"] if want is None else want
        data["bookmarks"] = [p for p in data["bookmarks"] if p != text]
        if on:
            data["bookmarks"].append(text)
        _save(data)
        return on


def _title(path: Path) -> str:
    """First Markdown heading of a file (or of a folder's README.md); else the last path segment."""
    fallback = path.name or str(path)
    target = path / "README.md" if path.is_dir() else path
    if target.suffix.lower() not in MARKDOWN:
        return fallback
    try:
        with open(target, "rb") as handle:
            head = handle.read(8192).decode("utf-8", errors="ignore")
    except OSError:
        return fallback
    fenced = False
    for line in head.splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
        elif not fenced:
            match = re.match(r"#\s+(.+?)\s*#*\s*$", line) or re.match(r"title:\s*[\"']?(.+?)[\"']?\s*$", line)
            if match:
                return re.sub(r"[`*_]", "", match.group(1)).strip() or fallback
    return fallback


def _visible(paths: list[str]) -> list[Path]:
    found = []
    for text in paths:
        try:
            path = Path(text).resolve(strict=True)
        except OSError:
            continue
        if _inside(path):
            found.append(path)
    return found


class Handler(BaseHTTPRequestHandler):
    server_version = "mdview"

    def log_message(self, fmt: str, *args) -> None:
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _permitted(self) -> bool:
        if self.headers.get("Host", "") not in ALLOWED_HOSTS:
            self._bytes(403, b"forbidden", "text/plain; charset=utf-8")
            return False
        origin = self.headers.get("Origin")
        if origin is not None and origin not in ALLOWED_ORIGINS:
            self._bytes(403, b"forbidden", "text/plain; charset=utf-8")
            return False
        return True

    def do_POST(self) -> None:
        if not self._permitted():
            return
        if urllib.parse.urlparse(self.path).path != "/bookmark":
            self._bytes(404, b"not found", "text/plain; charset=utf-8")
            return
        if self.headers.get("Origin") not in ALLOWED_ORIGINS:
            self._bytes(403, b"forbidden", "text/plain; charset=utf-8")
            return
        if self.headers.get("Content-Type", "").split(";")[0].strip().lower() != "application/json":
            self._bytes(415, b"json only", "text/plain; charset=utf-8")
            return
        try:
            length = int(self.headers.get("Content-Length", ""))
            requested = json.loads(self.rfile.read(length)).get("path") if 0 < length <= 4096 else None
            found = Path(requested).resolve(strict=True)
        except (ValueError, TypeError, AttributeError, OSError):
            self._bytes(400, b"bad request", "text/plain; charset=utf-8")
            return
        if not found.is_absolute() or not _inside(found):
            self._bytes(403, b"forbidden", "text/plain; charset=utf-8")
            return
        self._json(200, {"bookmarked": toggle_bookmark(found)})

    def do_GET(self) -> None:
        if not self._permitted():
            return
        path = urllib.parse.urlparse(self.path).path
        if path == "/bookmark":
            self.send_response(405)
            self.send_header("Allow", "POST")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if path == "/state":
            self._state()
            return
        if path == "/health":
            self._bytes(200, b"ok", "text/plain; charset=utf-8")
            return
        if path in ("/", "/index.html"):
            self._static(STATIC / "index.html")
            return
        if path == "/app.css":
            self._static(STATIC / "app.css")
            return
        if path == "/app.js":
            self._static(STATIC / "app.js")
            return
        if path.startswith("/vendor/"):
            self._static(VENDOR / Path(path).name)
            return
        if path == "/raw":
            self._raw()
            return
        if path == "/list":
            self._list()
            return
        if path == "/browse":
            self._browse()
            return
        self._bytes(404, b"not found", "text/plain; charset=utf-8")

    def _opened_path(self) -> tuple[Path | None, bool]:
        requested = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("path", [""])[0]
        if not requested:
            return None, False
        candidate = Path(requested).expanduser()
        if not candidate.is_absolute():
            self._bytes(400, b"path must be absolute", "text/plain; charset=utf-8")
            return None, True
        try:
            found = candidate.resolve(strict=True)
        except FileNotFoundError:
            if not _inside(candidate.resolve(strict=False)):
                self._bytes(403, b"forbidden", "text/plain; charset=utf-8")
                return None, True
            self._bytes(404, b"not found", "text/plain; charset=utf-8")
            return None, True
        if not _inside(found):
            self._bytes(403, b"forbidden", "text/plain; charset=utf-8")
            return None, True
        return found, False

    def _visible_parent(self, directory: Path) -> str | None:
        parent = _parent(directory)
        if parent and _inside(Path(parent).resolve()):
            return parent
        return None

    def _visible_entries(self, directory: Path) -> list[dict]:
        entries = []
        for entry in _list_dir(directory):
            try:
                if _inside(Path(entry["path"]).resolve(strict=True)):
                    entries.append(entry)
            except OSError:
                continue
        return entries

    def _browse(self) -> None:
        target, failed = self._opened_path()
        if failed:
            return
        if target is None:
            self._bytes(400, b"missing path", "text/plain; charset=utf-8")
            return
        root = _project_root(target)
        if not _inside(root):
            self._bytes(403, b"forbidden", "text/plain; charset=utf-8")
            return
        directory = target if target.is_dir() else target.parent
        listings = {str(folder): self._visible_entries(folder) for folder in _chain(directory, root)}
        self._json(
            200,
            {
                "root": str(root),
                "parent": self._visible_parent(root),
                "label": _pretty(root),
                "current": str(target) if target.is_file() else "",
                "listings": listings,
            },
        )

    def _list(self) -> None:
        target, failed = self._opened_path()
        if failed:
            return
        if target is None:
            self._bytes(400, b"missing path", "text/plain; charset=utf-8")
            return
        directory = target if target.is_dir() else target.parent
        self._json(
            200,
            {
                "path": str(directory),
                "parent": self._visible_parent(directory),
                "label": _pretty(directory),
                "entries": self._visible_entries(directory),
            },
        )

    def _state(self) -> None:
        data = _load()
        recent = {r["path"]: r.get("time", "") for r in data["recent"]}
        mark = lambda p: {"name": p.name or str(p), "title": _title(p), "path": str(p), "kind": "dir" if p.is_dir() else "file"}
        self._json(
            200,
            {
                "bookmarks": [mark(p) | {"label": _pretty(p)} for p in _visible(data["bookmarks"])],
                "recent": [
                    mark(p) | {"label": _pretty(p), "time": recent.get(str(p), "")}
                    for p in _visible([r["path"] for r in data["recent"]])
                ],
            },
        )

    def _json(self, status: int, payload: dict) -> None:
        self._bytes(status, json.dumps(payload, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def _raw(self) -> None:
        found, failed = self._opened_path()
        if failed:
            return
        if found is None:
            self._bytes(400, b"missing path", "text/plain; charset=utf-8")
            return
        if not found.is_file():
            self._bytes(404, b"not a file", "text/plain; charset=utf-8")
            return
        stat = found.stat()
        etag = f'"{stat.st_mtime_ns:x}-{stat.st_size:x}"'
        if self.headers.get("If-None-Match") == etag:
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return
        body = found.read_bytes()
        content_type = TYPES.get(found.suffix.lower(), "")
        if not content_type:
            content_type = "text/plain; charset=utf-8" if _text(body) else "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("ETag", etag)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _static(self, file: Path) -> None:
        if not file.is_file():
            self._bytes(404, b"not found", "text/plain; charset=utf-8")
            return
        self._bytes(200, file.read_bytes(), TYPES.get(file.suffix.lower(), "application/octet-stream"))

    def _bytes(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)


def _text(body: bytes) -> bool:
    if b"\0" in body[:1024]:
        return False
    try:
        body.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def healthy() -> bool:
    try:
        with urllib.request.urlopen(f"http://{HOST}:{PORT}/health", timeout=0.4) as response:
            return response.status == 200
    except (urllib.error.URLError, TimeoutError, OSError):
        return False


def ensure_server() -> None:
    ensure_vendor()
    if healthy():
        return
    STATE.mkdir(parents=True, exist_ok=True)
    log = open(STATE / "server.log", "a", encoding="utf-8")
    subprocess.Popen(
        [sys.executable, str(Path(__file__).resolve()), "serve"],
        stdout=log,
        stderr=log,
        stdin=subprocess.DEVNULL,
        start_new_session=True,
    )
    for _ in range(50):
        if healthy():
            return
        time.sleep(0.1)
    raise SystemExit("mdview: the local page did not start. See ~/.local/share/mdview/server.log")


def serve() -> None:
    ensure_vendor()
    httpd = ThreadingHTTPServer((HOST, PORT), Handler)
    httpd.serve_forever()


def main() -> None:
    parser = argparse.ArgumentParser(description="Open Markdown in a browser page that follows file saves.")
    parser.add_argument("files", nargs="*", type=Path)
    parser.add_argument("--bookmark", nargs="?", const=".", type=Path, metavar="PATH", help="bookmark a file or folder (default: current folder)")
    parser.add_argument("--no-open", action="store_true", help="print the URL without opening a browser")
    if len(sys.argv) > 1 and sys.argv[1] == "serve":
        serve()
        return
    args = parser.parse_args()
    if args.bookmark is not None:
        target = args.bookmark.expanduser().resolve(strict=True)
        allow_root(_project_root(target))
        toggle_bookmark(target, True)
        print(f"mdview: bookmarked {target}")
        return
    for file in args.files:
        found = file.expanduser().resolve(strict=True)
        if not found.is_file():
            raise SystemExit(f"mdview: not a file: {found}")
        allow_root(_project_root(found))
        add_recent(found)
    ensure_server()
    if not args.files:
        print(page_url(None))
        if not args.no_open:
            webbrowser.open(page_url(None))
    for file in args.files:
        found = file.expanduser().resolve(strict=True)
        url = page_url(found)
        print(url)
        if not args.no_open:
            webbrowser.open(url)


if __name__ == "__main__":
    main()
