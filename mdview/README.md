# mdview

Local Markdown viewer. The browser receives the file’s current text and draws it. Saving the file updates the open page. ` ```mermaid ` blocks are drawn with Mermaid 12, using the ELK layout. Each diagram and each image has a Zoom button. On the page and in that zoom view, drag to scroll, and use +/−/0 or a pinch to zoom.

```bash
mdview docs/planner-architecture.md
```

The command prints one URL and opens it:

```text
http://127.0.0.1:47321/?path=/absolute/path/to/file.md
```

Pass `--no-open` to print the URL without opening a browser. The server listens only on `127.0.0.1`. A later `mdview` reuses it.

Relative links and images are resolved from the Markdown file’s directory. A link to another `.md` file opens in this viewer. Other files are served from that same directory. Links that only jump to a heading stay on the page.

A Files button at the left edge opens a collapsible sidebar of Markdown files. It starts at the git repository that contains the open file, and folders that contain no Markdown stay out of the list.

## Bookmarks and recent files

`mdview` with no arguments opens the home page at `/`: Bookmarks and the last 20 files opened with `mdview`. `mdview --bookmark [path]` bookmarks a file or folder (default: the current folder). The star at the top right of a page, and the star on each folder in the Files sidebar, toggle a bookmark. Data is in `~/.local/share/mdview/state.json` (mode 600).

Requires Python 3. Mermaid, Marked, and DOMPurify are downloaded once into `static/vendor/`.

## Security

The server listens on `127.0.0.1`. A request is rejected unless its Host header is `127.0.0.1:47321` or `localhost:47321`. A request whose Origin is not `http://127.0.0.1:47321` or `http://localhost:47321` is rejected. `/raw`, `/list`, and `/browse` only read inside the git root of a file opened with `mdview`. A file that is not in a git repository is limited to its own directory. Markdown is sanitized with DOMPurify before it is shown. The downloaded Mermaid, Marked, and DOMPurify files are checked against pinned SHA-256 hashes. Bookmarks and recent files outside the allowed folders are not shown. Only the command line adds allowed folders; the server cannot. The one write, `POST /bookmark`, needs an allowed Origin, a JSON Content-Type, and a path inside an allowed folder. Bookmark and recent paths are inserted as text, never as HTML.
