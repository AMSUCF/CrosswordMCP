"""Finding and downloading puzzles from the Crossword Nexus blog.

The blog is a WordPress site, so its public REST API lists the puzzle posts, and
each post links its puzzle file under ``/downloads/site_puzzles/``. This project
is not affiliated with Crossword Nexus; it reads the same public pages a browser
does, and each puzzle keeps the copyright line its constructor gave it.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Any

import anyio

from .puzzle import clean_text

SITE = "https://crosswordnexus.com"
API = f"{SITE}/blog/wp-json/wp/v2"
DOWNLOADS = f"{SITE}/downloads/site_puzzles/"
PLAYABLE = ("ipuz", "jpz")
USER_AGENT = "voice-crossword-mcp/0.1 (accessible crossword player)"
MAX_BYTES = 5_000_000
TIMEOUT = 20

_FILE_LINK = re.compile(r"/downloads/site_puzzles/([A-Za-z0-9_.\-%]+\.(?:ipuz|jpz|vpuz|puz|rgz))", re.I)
_KIND_CATEGORY = {"crossword": "Crosswords", "variety": "Variety Puzzles", "any": "Puzzles"}
# Blog categories whose puzzles are known not to work by voice, whatever their file format.
UNPLAYABLE_TYPES = {"Acrostic", "Patreon Acrostics", "Consonant Companions", "Shapeshifters"}
_categories: dict[int, str] = {}


class NexusError(Exception):
    """A download or lookup problem, worded so it can be spoken to the player."""


def allowed_hosts() -> set[str]:
    extra = os.environ.get("VOICE_CROSSWORD_ALLOWED_HOSTS", "")
    return {"crosswordnexus.com", "www.crosswordnexus.com",
            *(h.strip().lower() for h in extra.split(",") if h.strip())}


def check_url(url: str) -> str:
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or (parts.hostname or "").lower() not in allowed_hosts():
        raise NexusError("I can only download puzzles from crosswordnexus.com over a secure connection.")
    return url


class _SameSiteRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _fetch(url: str) -> tuple[bytes, dict[str, str]]:
    check_url(url)
    opener = urllib.request.build_opener(_SameSiteRedirects)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with opener.open(request, timeout=TIMEOUT) as response:
            data = response.read(MAX_BYTES + 1)
            headers = {k.lower(): v for k, v in response.headers.items()}
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise NexusError("Crossword Nexus doesn't have a puzzle at that address.") from exc
        raise NexusError(f"Crossword Nexus answered with an error, code {exc.code}. Try again shortly.") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise NexusError("I couldn't reach Crossword Nexus. Check the internet connection and try again.") from exc
    if len(data) > MAX_BYTES:
        raise NexusError("That file is too large to be a crossword puzzle.")
    return data, headers


async def fetch(url: str) -> tuple[bytes, dict[str, str]]:
    return await anyio.to_thread.run_sync(_fetch, url)


async def download_puzzle(filename: str) -> bytes:
    data, _ = await fetch(DOWNLOADS + urllib.parse.quote(filename))
    return data


def filename_from_url(url: str) -> str | None:
    """Pull the puzzle file name out of a download link or an online-solver link."""
    match = _FILE_LINK.search(urllib.parse.unquote(url))
    return match.group(1) if match else None


async def _category_names() -> dict[int, str]:
    if not _categories:
        try:
            data, _ = await fetch(f"{API}/categories?per_page=100&_fields=id,name")
            _categories.update({int(c["id"]): clean_text(c["name"]) for c in json.loads(data)})
        except (NexusError, ValueError, KeyError, TypeError):
            pass  # listing still works without category names
    return _categories


def _spoken_date(iso: str) -> str:
    try:
        when = datetime.fromisoformat(iso)
    except ValueError:
        return ""
    return f"{when.strftime('%B')} {when.day}, {when.year}"


async def list_posts(search: str | None = None, kind: str = "crossword",
                     limit: int = 5, offset: int = 0) -> dict[str, Any]:
    """One page of puzzle posts, newest first, each with the puzzle files it links."""
    names = await _category_names()
    query: dict[str, Any] = {"per_page": limit, "offset": offset,
                             "_fields": "id,date,link,title,content,categories"}
    wanted = _KIND_CATEGORY.get(kind, "Puzzles")
    category_id = next((cid for cid, name in names.items() if name == wanted), None)
    if category_id:
        query["categories"] = category_id
    if search:
        query["search"] = search
    data, headers = await fetch(f"{API}/posts?{urllib.parse.urlencode(query)}")
    try:
        raw_posts = json.loads(data)
    except ValueError as exc:
        raise NexusError("Crossword Nexus sent back something I couldn't read.") from exc

    posts = []
    for post in raw_posts:
        title = clean_text(post.get("title", {}).get("rendered"))
        number = re.search(r"Puzzle\s*#\s*(\d+)", title)
        name = re.sub(r"^Puzzle\s*#\s*\d+\s*:?\s*", "", title).strip() or title
        files: list[str] = []
        for found in _FILE_LINK.findall(post.get("content", {}).get("rendered", "")):
            found = urllib.parse.unquote(found)
            if found not in files:
                files.append(found)
        kinds = [names[c] for c in post.get("categories", [])
                 if c in names and names[c] not in ("Puzzles", "Collabs", "Guest Puzzles")]
        posts.append({
            "number": int(number.group(1)) if number else None, "title": name,
            "date": _spoken_date(post.get("date", "")), "types": kinds,
            "files": [f for f in files if f.rsplit(".", 1)[-1].lower() in PLAYABLE],
            "other_files": [f for f in files if f.rsplit(".", 1)[-1].lower() not in PLAYABLE],
            "post_url": post.get("link", ""),
        })
    total = int(headers.get("x-wp-total") or len(posts))
    return {"total": total, "offset": offset, "raw_count": len(raw_posts), "posts": posts}
