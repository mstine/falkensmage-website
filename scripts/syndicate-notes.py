#!/usr/bin/env python3
"""syndicate-notes.py — send each due note to Mastodon and Bluesky, and record where it went.

    python3 scripts/syndicate-notes.py check    # is anything due? (no network when nothing is)
    python3 scripts/syndicate-notes.py post     # post what is due, record each success

Stdlib only, Python 3.10-compatible. `check` is the cheap half a schedule runs often: it does
nothing unless a note is due and not yet syndicated. `post` is the half that publishes. Neither
runs against anything real in tests (tests/test-notes.py arms a guard that raises on any
non-loopback connection).

The one rule: at most one post per note per platform
----------------------------------------------------
A public post cannot be taken back quietly, so whatever fails and whenever it fails, a note
goes to a platform once. Everything below serves that rule.

How to write a note
-------------------
A file content/notes/SLUG.md holding YAML front matter between --- lines and a body:

    ---
    date: 2026-10-30T09:30:00-05:00
    ---
    The text of the note.

The format is strict because this script reads the file itself, and a second opinion on the
date or the URL would drift from Hugo's. Keys are `date` (required, RFC 3339 with an explicit
offset or Z) and `draft` (optional, true or false), and nothing else. The filename stem is
lowercase letters, digits and hyphens, and is not `index`. A bare date, a date with no
offset, TOML front matter and an empty body are refused too: Hugo reads the first two as UTC
without saying so. Anything else is a loud failure naming the file.
`hugo new content notes/SLUG.md` writes a file that passes.

A note may carry images
-----------------------
A note with images is a page bundle: content/notes/SLUG/index.md (the same format as above)
beside its files, named 1.png, 2.jpg, 3.gif, 4.webp (a number from 1, then png, jpg, gif or
webp). The note is named by the directory, so its page, its permalink /notes/SLUG/ and its key
in data/syndication.json are the same as a flat note's. A slug may exist in one shape only.
Anything else in a bundle, a slug present as both SLUG.md and SLUG/index.md, and a directory
with no index.md are logged (with a ::warning) and skipped: one malformed bundle must never
stop every other note from going out. tests/validate-notes.sh, the deploy gate, treats each of
those as a failure (see shape_problems), so they cannot reach the live site unnoticed.
The images live on the site only. The copies stay text, and the copy of a note that has images
ends with the note's own link, so a reader can tell there is more (see with_link).

Run order
---------
`post`:
  1. git pull --rebase origin main, so the state is the tip of main at post time, never the
     commit this run was created at. actions/checkout fixes its ref when a run is created; a
     run that queued behind another would otherwise read old state and post again.
  2. Load the notes and data/syndication.json. A missing or malformed state file posts nothing
     and exits 1: empty state would mean "post everything".
  3. Work out what is due itself, oldest first. It never trusts `check`.
  4. Per due note: wait for its page to be live, read the text from that page, then per
     platform not yet recorded: post, and commit and push the record before the next post.

The text that goes out is read from the live page's e-content. Hugo stays the only Markdown
parser (a second converter in Python would be a second, drifting opinion), and the same fetch
proves the page is live, so "live before posting" cannot be skipped. A [text](url) link
becomes `text (url)`; a bare URL stays bare.

Length
------
A note that fits goes out whole. Over the limit (Bluesky 300 graphemes, Mastodon 500 characters)
`fit` cuts it at a word boundary and ends it with an ellipsis, a space and the note's own URL, so
the post links back to the full note.
 * Graphemes: Python's stdlib has no grapheme segmentation, so Bluesky's length is the number of
   code points. A grapheme holds at least one code point, so len() can only overcount: a note we
   pass is never rejected by the 300-grapheme limit, and the 3000-byte limit (at most 1200 bytes
   for 300 code points) cannot bind. The cost, accepted: an emoji-dense note near the limit is
   cut a little early. "Fits" means fits by this measure. Cuts land on whitespace, so a cluster
   is only split when a single word is longer than the room.
 * Mastodon counts every link as 23 characters whatever its length, so a long link does not
   cut a note that fits. The limit is a constant (500), not read from the instance.
 * A single word longer than the room is cut hard, never inside a link (the link is dropped
   whole instead), and a tag cut that way gets no facet.

The at-most-once protocol
-------------------------
 * Each success is committed and pushed before the next post, because a runner's disk is not
   durable. If the push fails after retries, the run stops at once: posting further with no
   way to record is the double post. The ::error line prints the note, platform and URL so
   the record can be committed by hand.
 * Mastodon gets an Idempotency-Key derived only from the note (sha256 of
   "falkensmage.com:mastodon:" plus the note's path), so a retry after a lost response, in the
   same run or the next, returns the first status instead of a second. Mastodon keeps keys
   "for up to 1 hour". The key holds nothing time-based.
 * A note dated more than 7 days ago (MAX_AGE) and not recorded is never posted: it is logged,
   gets a ::warning and exits 0. That bounds the damage of a bad revert, and it makes a
   backdated note a deliberate publish-here-only.

 * Bluesky gets a record key derived only from the note (see tid). The key is the guarantee: a
   second createRecord on a used key cannot create a second record, at any time, however the
   first attempt ended. Before creating, getRecord asks whether the post already exists and
   adopts its URI if so; createRecord runs only after a clean RecordNotFound, and any other
   answer posts nothing. A lost response or a lost record therefore cannot make a second post.
   The key is made from the note's path and date, so a date edited after a post whose record
   was also lost would make a new key; the state file is what normally prevents that.
 * Each platform is tried independently. If Mastodon fails, Bluesky is still tried, and the
   reverse; only the platform that failed is retried next run, with no deploy, because the
   page is already live.

Residual risk, accepted: a Mastodon post succeeds, every push retry fails, and the next run is
more than an hour later, so the key has expired. Then that one note double-posts on Mastodon.
It needs GitHub's git service to fail at that exact moment and the schedule to then stall for
an hour, and the run has already gone red with the URL printed for hand-commit. Hardening it
would need a write-ahead commit per post or scraping one's own timeline back into text;
neither earns its place.

What each failure does
----------------------
    Nothing due                             state unchanged, exit 0, no network
    Due, page not live (check)              exit 0 with deploy=true
    Page never goes live / no e-content     nothing posted, exit 1
    Mastodon 5xx, 429, timeout (3 tries)    state unchanged, exit 1, retried with the same key
    401, 403, 422, any 3xx                  state unchanged, exit 1, no retry, no redirect followed
    Post succeeded, response lost           exit 1; the next run gets the same status by key
    Post succeeded, push fails              stop at once, exit 1, ::error prints the URL
    Rebase conflict on the state file       git rebase --abort, exit 1
    State file missing or malformed         nothing posted, exit 1
    Note malformed                          nothing posted, exit 1
    Secret absent                           that platform fails, exit 1 (a due note silently
                                            not going out is the failure)
    Mastodon fails                          Bluesky is tried anyway; retried next run, same key
    Bluesky fails after Mastodon succeeded  Mastodon recorded, exit 1; next run posts only Bluesky
    Bluesky post made, response lost        exit 1; the next run adopts the post by getRecord
    getRecord answers other than a record   nothing created, exit 1; red until it answers
      or RecordNotFound
    Session login fails or wrong DID        tried once per run, nothing posted to Bluesky, exit 1
    Note older than 7 days, not recorded    never posted, exit 0, ::warning
    No link but the note's own              no card, posted as before
    Card page not 200, no title, or any     posted with no card, a log line, exit unchanged
      card error
    Thumb too big, not an image, or         card with no thumb, a log line
      upload failed
    PDS refuses the card (400)              posted again without it, same key, getRecord first

Env: MASTODON_ACCESS_TOKEN (sent as a Bearer header only), BLUESKY_APP_PASSWORD (sent in the
createSession body only; the session token it returns goes in a header only), GITHUB_OUTPUT (pending, deploy and
recorded are written there when set), DRY_RUN=1 (fetch, compute and log sizes; no POST, no git).

Mastodon coverage (opt out explicitly, never by omission)
---------------------------------------------------------
In: POST /api/v1/statuses with `status`, `visibility=public`, `language=en`, a Bearer header
and an Idempotency-Key. Visibility is set explicitly, never left to the account default.
Out, on purpose: media_ids and poll fields (images live on the site only, and the copy of a note
with images ends with the note's link; polls were not requested);
in_reply_to_id, quoted_status_id and quote_approval_policy (a note is a standalone post);
sensitive and spoiler_text (a note has no field for them); scheduled_at (scheduling here must
follow the page going live, which native scheduling cannot); PUT, DELETE, history, source and
the favourite, reblog, bookmark, pin, mute, translate and context methods (post once, never
edit or engage; a correction is a human act); GET /api/v2/instance for limits (length rules
are constants); reading one's own timeline to detect a prior post (see the residual risk).

Bluesky coverage, AT Protocol (opt out explicitly, never by omission)
---------------------------------------------------------------------
In: com.atproto.server.createSession with the handle and an app password (one session per
run, made only when a post is pending, the DID checked against BLUESKY_DID); getRecord (adopts a
post whose record was lost); createRecord with repo, collection, a deterministic rkey and a
record holding $type, text, createdAt, langs ["en"], facets when there are any and an embed of
type app.bsky.embed.external when the note links a page other than itself; facets #link and #tag
with UTF-8 byte offsets; com.atproto.repo.uploadBlob, one attempt, for the card's thumb.
Out, on purpose: facet #mention (needs handle resolution; an @name stays plain text); bare
domains as links (reference detection needs a TLD list; Hugo emits links with a scheme); embed
images, video, record and recordWithMedia (images live on the site only, and the copy of a
note with images ends with the note's link); a card for any link but the first (one card per post is what a reader sees); a card for
the note's own permalink (the post already is that page); twitter:*, oEmbed and JSON-LD metadata
(og plus <title> and the meta description is enough); resizing or recompressing a thumb (stdlib
has no image codec; essay covers are 1200x630 JPEG crops well under the limit); retrying
uploadBlob (the thumb is best effort); a card in DRY_RUN (uploadBlob is a write); reply, labels,
tags, entities, threadgate, postgate (not requested); putRecord, applyWrites, deleteRecord,
listRecords, swapCommit and validate (post once; createRecord plus a deterministic key is
enough, and putRecord would silently overwrite); refreshSession (a session lasts one run); PDS
discovery from the DID document (bsky.social is the documented entryway).

Link cards (Bluesky only)
-------------------------
On Bluesky the card is what draws the click, and a link in plain text has none.
 * The target is the first http(s) link in the note's text, as read from the live page and before
   any cut, that is not the note's own permalink. No such link means the post goes out exactly as
   it would with no card code: no fetch, no upload, no log line.
 * The page is fetched once, with a 10 s timeout and no credentials, through its own opener that
   follows up to 5 redirects. The API opener never follows one, so the session token cannot be
   sent anywhere a redirect points.
 * Only the first 1,000,000 bytes are read, and only meta tags and <title> are parsed. Fetched
   HTML is untrusted: nothing in it is executed or followed except the one og:image fetch.
 * The title (og:title, else <title>) and the description (og:description, else the meta
   description, else empty) are made single-line and capped at 300 and 1000 code points. No
   title means no card, because a card with an empty title renders as a blank box.
 * The thumb is og:image, resolved against the page's final address, only if it is JPEG, PNG or
   WebP by its bytes (never by a header) and at most 1,000,000 bytes, uploaded once. Otherwise the
   card goes without a thumb.
 * The card is built once per post, before the getRecord/createRecord loop, so the record key and
   the at-most-once protocol are unchanged. On the rare adopt path the uploaded blob is never
   referenced, and the PDS discards it.
 * A 400 from createRecord for a record carrying a card makes the same getRecord-first loop run
   once more, on the same key, without the card. The PDS wrote nothing the first time, and
   getRecord is asked again, so one note can never become two records.
 * A card is made once, at post time. A target that was not live then gets no card, and a post is
   never edited to add one.
 * Mastodon needs no card code: the instance builds its own from the link's OG tags.

Logs carry slugs, platforms and counts, never a token, a password and never note text. Card lines
carry the slug and a fixed reason or an exception's type name, never the link, the title or the
page's text.
"""
import collections
import datetime
import hashlib
import html.parser
import http.client
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NOTES = ROOT / "content" / "notes"
STATE = ROOT / "data" / "syndication.json"
SITE = "https://falkensmage.com"
MASTODON = "https://mastodon.social/api/v1/statuses"
MASTODON_POST_PREFIX = "https://mastodon.social/@falkensmage/"
BLUESKY = "https://bsky.social"
BLUESKY_HANDLE = "falkensmage.com"
BLUESKY_DID = "did:plc:hrfsenvxai7pczill6ryqnky"
BLUESKY_WEB = "https://bsky.app/profile/falkensmage.com/post/"
COLLECTION = "app.bsky.feed.post"
UA = "falkensmage-note-syndicator (+https://falkensmage.com/)"
TIMEOUT = 20
TRIES = 3
WAIT = 5
LIVE_TRIES = 60       # a deploy takes 1 to 7.5 minutes: 60 tries at 15 seconds is 15 minutes
LIVE_WAIT = 15
PUSH_TRIES = 5
PUSH_WAIT = 10
GIT_TIMEOUT = 120
MAX_BYTES = 2 * 1024 * 1024
MAX_AGE = datetime.timedelta(days=7)
REMOTE = "origin"
BRANCH = "main"
PLATFORMS = ("mastodon", "bluesky")
EMBED_EXTERNAL = "app.bsky.embed.external"
CARD_TIMEOUT = 10
CARD_PAGE_BYTES = 1_000_000
CARD_REDIRECTS = 5
BLOB_MAX = 1_000_000   # Bluesky's limit for a thumb
CARD_TITLE_MAX = 300
CARD_DESC_MAX = 1000
GIT_ID = ["-c", "user.name=github-actions[bot]",
          "-c", "user.email=41898282+github-actions[bot]@users.noreply.github.com",
          "-c", "commit.gpgsign=false"]
TOKEN_RE = re.compile(r"[\x21-\x7e]+")
SLUG_RE = re.compile(r"[a-z0-9][a-z0-9-]*")
DATE_RE = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:Z|[+-]\d\d:\d\d)")
PATH_RE = re.compile(r"/notes/[a-z0-9][a-z0-9-]*/")

Note = collections.namedtuple("Note", "slug path date draft images", defaults=(0,))
# Note.images is the number of image files in the note's bundle (0 for a flat note).
IMAGE_RE = re.compile(r"[1-9][0-9]*\.(?:png|jpg|gif|webp)")


class NoteError(Exception):
    """A note file does not follow the format. The message names the file."""


class StateError(Exception):
    """data/syndication.json is missing or malformed."""


class GitError(Exception):
    """The checkout could not be brought to the tip of main. Nothing was posted."""


class PostError(Exception):
    """A platform did not take the post. Safe to log: it never holds the token or note text."""


class _CardRejected(PostError):
    """createRecord answered 400 for a record carrying a link card: no record was written, and
    the card is the likely cause."""


class RecordError(Exception):
    """A post succeeded and could not be made durable. Carries what a human needs to commit it."""

    def __init__(self, note, platform, url, why):
        super().__init__(why)
        self.note, self.platform, self.url, self.why = note, platform, url, why


# No redirect handler: an Authorization header must never follow a redirect, so any 3xx raises.
# No ProxyHandler: a token or password only ever goes to the host named in MASTODON or BLUESKY. UnknownHandler is
# required, or an unknown scheme returns None silently.
OPENER = urllib.request.OpenerDirector()
for _h in (urllib.request.UnknownHandler(), urllib.request.HTTPDefaultErrorHandler(),
           urllib.request.HTTPErrorProcessor(), urllib.request.HTTPHandler(),
           urllib.request.HTTPSHandler()):
    OPENER.add_handler(_h)


class _CardRedirect(urllib.request.HTTPRedirectHandler):
    max_redirections = 5   # must equal CARD_REDIRECTS (defined with the other constants)


# Separate from OPENER on purpose: OPENER carries credentials and must never follow a redirect,
# and nothing secret is ever sent on CARD_OPENER. Like OPENER, it has no ProxyHandler.
CARD_OPENER = urllib.request.OpenerDirector()
for _h in (urllib.request.UnknownHandler(), urllib.request.HTTPDefaultErrorHandler(),
           _CardRedirect(), urllib.request.HTTPErrorProcessor(), urllib.request.HTTPHandler(),
           urllib.request.HTTPSHandler()):
    CARD_OPENER.add_handler(_h)


def log(msg):
    print(f"syndicate-notes: {msg}", flush=True)


def utcnow():
    return datetime.datetime.now(datetime.timezone.utc)


def one_line(value, limit=300):
    """Single-line, control-free, capped text. Always used after a fixed prefix, so a server's
    text cannot start a line with `::`, which the runner would read as a workflow command."""
    s = "".join(" " if (c.isspace() or ord(c) < 32 or ord(c) == 127) else c for c in str(value))
    s = " ".join(s.split())
    return s if len(s) <= limit else s[:limit].rstrip() + "…"


def annotate(level, msg):
    print(f"::{level} title=Notes::{one_line(msg)}", flush=True)


def gh_output(**values):
    path = os.environ.get("GITHUB_OUTPUT")
    if not path:
        return
    with open(path, "a", encoding="utf-8") as f:
        for key, value in values.items():
            f.write(f"{key}={value}\n")


def git(*args, ident=False):
    """`git -C ROOT ...` with an argument list, never a shell. Failure to run is a returncode 1."""
    cmd = ["git", "-C", str(ROOT)] + (GIT_ID if ident else []) + list(args)
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=GIT_TIMEOUT, env=env)
    except (OSError, subprocess.TimeoutExpired) as e:
        return subprocess.CompletedProcess(cmd, 1, "", type(e).__name__)


def rebase_in_progress():
    for name in ("rebase-merge", "rebase-apply"):
        r = git("rev-parse", "--git-path", name)
        if r.returncode == 0 and (ROOT / r.stdout.strip()).exists():
            return True
    return False


def pull_main():
    """Bring the checkout to the tip of main. `post` does this before it reads state: a run that
    queued behind another was created at an older commit and would otherwise read stale state."""
    r = git("pull", "--rebase", REMOTE, BRANCH, ident=True)
    if r.returncode != 0:
        if rebase_in_progress():
            git("rebase", "--abort")
        raise GitError(f"could not pull {REMOTE} {BRANCH}: {one_line(r.stderr, 160)}")


# --- the note format --------------------------------------------------------------------

def read_note(path, bundle=False):
    """One note file as a Note(slug, path, date, draft, images), or NoteError naming the file.
    With bundle=True `path` is SLUG/index.md and the note is named by its directory."""
    path = Path(path)
    label = f"{path.parent.name}/{path.name}" if bundle else path.name

    def bad(why):
        raise NoteError(f"{label}: {why}")

    if path.suffix != ".md":
        bad("not a .md file")
    if bundle:
        if path.name != "index.md":
            bad("a bundle's note file must be index.md")
        slug = path.parent.name
    else:
        slug = path.stem
    if not SLUG_RE.fullmatch(slug):
        bad("the " + ("directory" if bundle else "filename") + " must be lowercase letters, digits "
            "and hyphens, starting with a letter or digit (Hugo lowercases the URL, so anything "
            "else would drift)")
    if slug == "index":
        bad("the filename cannot be index")
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        bad(f"unreadable ({type(e).__name__})")
    lines = text.replace("\r\n", "\n").split("\n")
    if lines[0] != "---":
        bad("front matter must open with a --- line (YAML only; TOML is refused)")
    try:
        end = lines.index("---", 1)
    except ValueError:
        bad("front matter has no closing --- line")
    fields = {}
    for line in lines[1:end]:
        found = re.fullmatch(r"([a-z]+): *(.*?) *", line)
        if not found:
            bad("a front matter line is not 'key: value'")
        key, value = found.groups()
        if key not in ("date", "draft"):
            bad(f"unknown front matter key {key!r} (only date and draft are allowed)")
        if key in fields:
            bad(f"front matter key {key!r} appears twice")
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        fields[key] = value
    if "date" not in fields:
        bad("date is required")
    if not DATE_RE.fullmatch(fields["date"]):
        bad("date must be RFC 3339 with an explicit offset or Z, like 2026-01-05T09:30:00-06:00")
    raw = fields["date"]
    try:
        date = datetime.datetime.fromisoformat(raw[:-1] + "+00:00" if raw.endswith("Z") else raw)
    except ValueError:
        bad("date is not a real date")
    draft = fields.get("draft", "false")
    if draft not in ("true", "false"):
        bad("draft must be true or false")
    if not "\n".join(lines[end + 1:]).strip():
        bad("the body is empty")
    images = 0
    if bundle:
        images = sum(1 for f in path.parent.iterdir() if IMAGE_RE.fullmatch(f.name))
    return Note(slug, f"/notes/{slug}/", date, draft == "true", images)


def scan_notes(directory):
    """(notes, problems): every note in the directory, oldest first, and one line per shape
    problem. `_index.md` and dotfiles are skipped. A subdirectory is a bundle if it holds
    index.md. A problem names the entry and skips it: a slug present as both SLUG.md and
    SLUG/index.md (both skipped, so neither shape is posted), a directory with no index.md, and
    a bundle holding anything but index.md and numbered image files. A file that breaks the note
    format is still a NoteError, as before."""
    directory = Path(directory)
    try:
        entries = sorted(directory.iterdir())
    except OSError:
        raise NoteError(f"{directory.name}: the notes directory is unreadable") from None
    names = {e.name for e in entries}
    dirs = {e.name for e in entries if e.is_dir()}
    notes, problems = [], []
    for entry in entries:
        if entry.name == "_index.md" or entry.name.startswith("."):
            continue
        if not entry.is_dir():
            if entry.suffix == ".md" and entry.stem in dirs:
                problems.append(f"{entry.stem}: present as both {entry.name} and "
                                f"{entry.stem}/index.md (one shape per slug); neither is used")
                continue
            notes.append(read_note(entry))
            continue
        if entry.name + ".md" in names:
            continue  # reported once, from the flat file
        try:
            inside = sorted(f for f in entry.iterdir() if not f.name.startswith("."))
        except OSError:
            problems.append(f"{entry.name}/: unreadable; skipped")
            continue
        index = entry / "index.md"
        if not index.is_file():
            problems.append(f"{entry.name}/: a directory with no index.md; skipped")
            continue
        stray = [f.name for f in inside if f.name != "index.md" and not IMAGE_RE.fullmatch(f.name)]
        if stray:
            problems.append(f"{entry.name}/: holds {', '.join(stray[:3])}"
                            f"{' and more' if len(stray) > 3 else ''}, which is not index.md or a numbered "
                            "image (1.png, 2.jpg, 3.gif, 4.webp); skipped")
            continue
        notes.append(read_note(index, bundle=True))
    return sorted(notes, key=lambda n: (n.date, n.slug)), problems


def shape_problems(directory):
    """The shape problems scan_notes found, for the deploy gate to fail on."""
    return scan_notes(directory)[1]


def load_notes(directory):
    """Every usable note in the directory, oldest first. A shape problem (see scan_notes) is
    logged, with a ::warning, and that entry skipped; it never stops the other notes."""
    notes, problems = scan_notes(directory)
    for line in problems:
        log(f"skipped: {line}")
        annotate("warning", f"skipped: {line}")
    return notes


# --- the state file ---------------------------------------------------------------------

def load_state(path):
    """The whole state document. A missing or malformed file raises StateError and is never
    read as "nothing recorded yet": empty state would mean post everything."""
    path = Path(path)

    def bad(why):
        raise StateError(f"{path.name}: {why}")

    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
    except FileNotFoundError:
        bad("is missing (it is committed to the repo; restore it, do not recreate it empty)")
    except (OSError, ValueError, RecursionError):
        bad("is not valid JSON")
    if not isinstance(doc, dict) or not isinstance(doc.get("notes"), dict):
        bad("has no notes object")
    for key, platforms in doc["notes"].items():
        if not PATH_RE.fullmatch(key):
            bad("a notes key is not a /notes/SLUG/ path")
        if not isinstance(platforms, dict):
            bad("a note's record is not an object")
        for platform, rec in platforms.items():
            if platform not in PLATFORMS:
                bad("a record names an unknown platform")
            if not isinstance(rec, dict) or not isinstance(rec.get("url"), str) or not rec["url"]:
                bad("a record has no string url")
    return doc


def write_state(path, doc):
    """Atomic: a temp file in the same directory, then os.replace. No directory is created: a
    state file whose directory is gone is a broken checkout, not a fresh start."""
    path = Path(path)
    body = json.dumps(doc, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".syndication-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(body)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def pending(notes, state, now, platforms=None):
    """[(note, [platform, ...])], oldest first: non-draft notes whose date has passed and that
    still lack a record on a platform in `platforms` (default: every registered poster). Hugo
    publishes a note when its date is not after now, and so does this. A note older than MAX_AGE
    that lacks a record is logged, warned about and left out: that bounds what a bad revert of
    the state file can re-post, and makes a backdated note a deliberate publish-here-only."""
    wanted = list(platforms or POSTERS)
    out = []
    for note in sorted(notes, key=lambda n: (n.date, n.slug)):
        if note.draft or note.date > now:
            continue
        done = state["notes"].get(note.path, {})
        todo = [p for p in wanted if p not in done]
        if not todo:
            continue
        if now - note.date > MAX_AGE:
            log(f"{note.slug}: older than {MAX_AGE.days} days and not syndicated; never posted")
            annotate("warning", f"{note.path} is older than {MAX_AGE.days} days and was never "
                                f"syndicated to {', '.join(todo)}; it will not be posted")
            continue
        out.append((note, todo))
    return out


# --- reading the live page --------------------------------------------------------------

_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source",
         "track", "wbr"}
_BLOCKS = {"p", "div", "section", "article", "header", "footer", "aside", "nav", "main",
           "figure", "figcaption", "blockquote", "pre", "h1", "h2", "h3", "h4", "h5", "h6", "hr",
           "table", "thead", "tbody", "tr", "td", "th", "dl", "dt", "dd", "details", "summary"}
_LISTS = {"ul", "ol"}
_SKIP = {"script", "style", "template", "noscript"}


def _collapse(parts):
    """Join text parts and collapse HTML whitespace per line; \\0 marks a <br>."""
    lines = [re.sub(r"[ \t\r\n\f]+", " ", line).strip(" ") for line in "".join(parts).split("\0")]
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines)


class _Extract(html.parser.HTMLParser):
    """The text of the first h-entry's first e-content. The minifier drops optional end tags
    (</p>, </li>), so a block start closes the previous block instead of relying on its end."""

    def __init__(self, base):
        super().__init__(convert_charrefs=True)
        self.base = base
        self.entry = None       # [tag, depth] inside the h-entry
        self.content = None     # [tag, depth] inside e-content
        self.found = False
        self.done = False
        self.blocks = []
        self.items = []
        self.cur = []
        self.list_depth = 0
        self.in_li = False
        self.href = None
        self.a_start = 0
        self.skip = 0

    # structure
    def handle_starttag(self, tag, attrs):
        if self.done:
            return
        a = {}
        for k, v in attrs:
            a.setdefault(k.lower(), v or "")
        toks = a.get("class", "").split()
        if self.entry is None:
            if "h-entry" in toks and tag not in _VOID:
                self.entry = [tag, 1]
            return
        if tag == self.entry[0] and tag not in _VOID:
            self.entry[1] += 1
        if self.content is None:
            if "e-content" in toks and tag not in _VOID:
                self.content = [tag, 1]
                self.found = True
            return
        if tag == self.content[0] and tag not in _VOID:
            self.content[1] += 1
        self._start_inside(tag, a)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if self.done or self.entry is None:
            return
        if self.content is not None:
            if tag == self.content[0]:
                self.content[1] -= 1
                if self.content[1] == 0:
                    self._finish()
                    return
            self._end_inside(tag)
        if tag == self.entry[0]:
            self.entry[1] -= 1
            if self.entry[1] == 0:
                self.done = True

    def handle_data(self, data):
        if self.content is not None and not self.done and not self.skip:
            self.cur.append(data)

    # inside e-content
    def _start_inside(self, tag, a):
        if tag in _SKIP:
            self.skip += 1
        elif self.skip:
            return
        elif tag == "br":
            self.cur.append("\0")
        elif tag == "li":
            if self.in_li:
                self._close_li()
            self._flush()
            self.in_li = True
        elif tag in _LISTS:
            self._flush()
            self.list_depth += 1
        elif tag == "a":
            href = a.get("href", "").strip()
            self.href = self._resolve(href) if href else None
            self.a_start = len(self.cur)
        elif tag in _BLOCKS:
            self._flush()

    def _end_inside(self, tag):
        if tag in _SKIP:
            self.skip = max(0, self.skip - 1)
        elif self.skip:
            return
        elif tag == "li":
            if self.in_li:
                self._close_li()
        elif tag in _LISTS:
            if self.in_li:
                self._close_li()
            self._flush()
            self.list_depth = max(0, self.list_depth - 1)
            if self.list_depth == 0 and self.items:
                self.blocks.append("\n".join("- " + item for item in self.items))
                self.items = []
        elif tag == "a":
            self._close_a()
        elif tag in _BLOCKS:
            self._flush()

    def _resolve(self, href):
        try:
            full = urllib.parse.urljoin(self.base, href)
            parts = urllib.parse.urlsplit(full)
            ok = parts.scheme in ("http", "https") and bool(parts.hostname)
        except ValueError:
            return None
        return full if ok else None

    def _close_a(self):
        href, self.href = self.href, None
        if href is None:
            return
        label = " ".join(_collapse(self.cur[self.a_start:]).split())
        bare = lambda s: re.sub(r"^https?://", "", s).rstrip("/")
        out = href if (not label or bare(label) == bare(href)) else f"{label} ({href})"
        self.cur[self.a_start:] = [out]

    def _flush(self):
        text = _collapse(self.cur)
        self.cur = []
        if text:
            (self.items if self.list_depth > 0 else self.blocks).append(text)

    def _close_li(self):
        self._flush()
        self.in_li = False

    def _finish(self):
        if self.in_li:
            self._close_li()
        self._flush()
        if self.items:
            self.blocks.append("\n".join("- " + item for item in self.items))
            self.items = []
        self.done = True


def page_text(html_text, base):
    """The plain text of the first h-entry's e-content, or None when either is absent or the
    text is empty. Whitespace collapses per block; paragraphs and other blocks join with a blank
    line; list items join with a single newline and a '- ' prefix; <br> is a newline; an anchor
    with an http(s) href becomes `label (href)`, or just the href when the label is the href
    (with or without scheme and trailing slash); relative hrefs resolve against `base`; images
    are ignored."""
    parser = _Extract(base)
    parser.feed(html_text)
    parser.close()
    if not parser.found:
        return None
    parser._finish()
    text = "\n\n".join(parser.blocks)
    return text or None


def fetch(url):
    """The page's HTML if it answers 200, else None (not deployed yet, or unreachable)."""
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html"})
    try:
        with OPENER.open(req, timeout=TIMEOUT) as r:
            if r.status != 200:
                return None
            body = r.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as e:
        e.close()
        return None
    except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException):
        return None
    if len(body) > MAX_BYTES:
        return None
    return body.decode("utf-8", errors="replace")


def with_link(note, text):
    """The text a copy starts from. A note that has images ends with its own link, so a reader
    of the copy can tell the images exist (they live on the site only). A note with no images,
    or one whose text already holds its own link, is returned as it was. When the text and the
    link together are over a platform's limit, `fit` cuts the text and keeps the link."""
    url = SITE + note.path
    if not note.images or url in text:
        return text
    return f"{text}\n\n{url}"


def live_text(note):
    """The note's text from its live page, None if the page is not live. A live page with no
    e-content is a PostError: waiting longer will not fix it."""
    page = fetch(SITE + note.path)
    if page is None:
        return None
    text = page_text(page, SITE + note.path)
    if text is None:
        raise PostError(f"{note.path}: the live page has no h-entry e-content to post")
    return text


def wait_live(note, tries):
    """live_text, retried LIVE_WAIT apart up to `tries` times. None if it never went live."""
    for attempt in range(tries):
        text = live_text(note)
        if text is not None:
            return text
        if attempt < tries - 1:
            time.sleep(LIVE_WAIT)
    return None


# --- posting ----------------------------------------------------------------------------

def idempotency_key(note):
    """Derived only from the note, so a retry (this run or the next) reuses it. Nothing
    time-based, and not SITE, which tests patch."""
    return hashlib.sha256(f"falkensmage.com:mastodon:{note.path}".encode()).hexdigest()


def _reason(err):
    """': <error>' from a JSON error body, single-line and capped; '' if there is none."""
    try:
        doc = json.loads(err.read(4096))
        reason = one_line(doc.get("error"), 200) if isinstance(doc, dict) and doc.get("error") else ""
    except (ValueError, RecursionError, AttributeError, OSError, http.client.HTTPException):
        return ""
    return f": {reason}" if reason else ""


def post_mastodon(note, text):
    """POST the status. Returns {url, id, posted}. 5xx, 429 and connection errors are retried
    (TRIES, WAIT apart) with the same Idempotency-Key, so a response lost after Mastodon took the
    post returns the first status instead of making a second. Any other status raises at once:
    no retry, and no redirect is followed, so the Authorization header never leaves. Raises
    PostError on anything but a 200 with a string id and a url on the account's own prefix (a
    response about someone else's status is never recorded)."""
    token = os.environ.get("MASTODON_ACCESS_TOKEN", "").strip()
    if not token:
        raise PostError("MASTODON_ACCESS_TOKEN is not set")
    if not TOKEN_RE.fullmatch(token):
        raise PostError("MASTODON_ACCESS_TOKEN holds characters that cannot be sent in a header")
    status = fit(text, MASTODON_LIMIT, SITE + note.path, mastodon_length)
    data = urllib.parse.urlencode([("status", status), ("visibility", "public"),
                                   ("language", "en")]).encode()
    req = urllib.request.Request(MASTODON, data=data, method="POST", headers={
        "Authorization": f"Bearer {token}", "Idempotency-Key": idempotency_key(note),
        "User-Agent": UA, "Accept": "application/json",
        "Content-Type": "application/x-www-form-urlencoded"})
    why = "no attempt"
    for attempt in range(TRIES):
        try:
            with OPENER.open(req, timeout=TIMEOUT) as r:
                status, body = r.status, r.read(MAX_BYTES + 1)
            break
        except urllib.error.HTTPError as e:
            try:
                if e.code < 500 and e.code != 429:
                    raise PostError(f"mastodon: HTTP {e.code}{_reason(e)}") from None
                why = f"HTTP {e.code}"
            finally:
                e.close()
        except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as e:
            why = f"unreachable ({type(e).__name__})"
        if attempt < TRIES - 1:
            time.sleep(WAIT)
    else:
        raise PostError(f"mastodon: failed ({why}) after {TRIES} tries")
    if len(body) > MAX_BYTES:
        raise PostError("mastodon: the response was larger than the size cap")
    if status != 200:
        raise PostError(f"mastodon: HTTP {status}")
    try:
        doc = json.loads(body)
    except (ValueError, RecursionError):
        raise PostError("mastodon: the response was not valid JSON") from None
    if (not isinstance(doc, dict) or not isinstance(doc.get("id"), str)
            or not isinstance(doc.get("url"), str)
            or not doc["url"].startswith(MASTODON_POST_PREFIX)):
        raise PostError("mastodon: the response is not a status on this account")
    return {"url": doc["url"], "id": doc["id"],
            "posted": utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")}


# --- Bluesky: facets, the record key, the session ---------------------------------------

_URL_RE = re.compile(r"(?:^|(?<=[\s(]))https?://\S+", re.IGNORECASE)
_TAG_RE = re.compile(r"(?:^|(?<=\s))[#＃](\S+)")
_ZERO_WIDTH = "­⁠ ​‌‍⃢"
B32 = "234567abcdefghijklmnopqrstuvwxyz"
TAG_MAX = 64


def find_urls(text):
    """[(start, end)] code-point spans of the links in `text`, ported from the reference detection
    in the AT Protocol's rich-text package: a link starts at the start of the text or after
    whitespace or `(`, runs to whitespace, drops one trailing . , ; : ! or ?, then drops a
    trailing `)` when the link holds no `(`."""
    spans = []
    for found in _URL_RE.finditer(text):
        start, end = found.span()
        url = found.group(0)
        if url[-1] in ".,;:!?":
            url, end = url[:-1], end - 1
        if url.endswith(")") and "(" not in url:
            url, end = url[:-1], end - 1
        if url.split("://", 1)[1]:
            spans.append((start, end))
    return spans


def _tag_spans(text):
    """[(start, end, tag)] for each hashtag: `#` at the start or after whitespace, trailing
    punctuation (any Unicode category P*) dropped, and the tag refused when empty, longer than
    64 code points, or made only of digits and punctuation."""
    out = []
    for found in _TAG_RE.finditer(text):
        tag = found.group(1)
        while tag and unicodedata.category(tag[-1]).startswith("P"):
            tag = tag[:-1]
        if not tag or len(tag) > TAG_MAX:
            continue
        if all(c.isdigit() or c in _ZERO_WIDTH or unicodedata.category(c).startswith("P") for c in tag):
            continue
        out.append((found.start(), found.start() + 1 + len(tag), tag))
    return out


def facets(text):
    """Bluesky facets for `text`, sorted by byteStart. Offsets are UTF-8 BYTES, not code points:
    text.encode("utf-8")[byteStart:byteEnd] is exactly the link or the #tag."""
    def byte_at(i):
        return len(text[:i].encode("utf-8"))

    found = []
    for start, end in find_urls(text):
        found.append((byte_at(start), byte_at(end), {
            "$type": "app.bsky.richtext.facet#link", "uri": text[start:end]}))
    for start, end, tag in _tag_spans(text):
        found.append((byte_at(start), byte_at(end), {
            "$type": "app.bsky.richtext.facet#tag", "tag": tag}))
    found.sort(key=lambda f: f[0])
    return [{"index": {"byteStart": b, "byteEnd": e}, "features": [feature]}
            for b, e, feature in found]


def tid(note):
    """The note's Bluesky record key, in TID syntax (13 base32-sortable characters, 64 bits: a
    zero bit, 53 bits of microseconds, 10 bits of clock id), which the PDS validates for this
    collection. Derived only from the note, so a retry, in this run or any later one, asks for
    the same record and a second createRecord on it cannot make a second post. `h` is the first 8
    bytes of sha256 of the note's path: its low digits fill the microseconds below the note's
    second, and 10 more bits are the clock id, so two notes collide only if dated in the same
    second and then at 1 in 2^30."""
    h = int.from_bytes(hashlib.sha256(note.path.encode()).digest()[:8], "big")
    micros = int(note.date.timestamp()) * 1_000_000 + h % 1_000_000
    value = (micros << 10) | ((h >> 20) & 0x3FF)
    return "".join(B32[(value >> (5 * (12 - i))) & 31] for i in range(13))


# --- length -----------------------------------------------------------------------------

MASTODON_LIMIT = 500
MASTODON_URL_CHARS = 23
BLUESKY_LIMIT = 300
ELLIPSIS = "…"


def mastodon_length(text):
    """Mastodon's count: every link is 23 characters, whatever its length."""
    spans = find_urls(text)
    return len(text) - sum(end - start for start, end in spans) + MASTODON_URL_CHARS * len(spans)


def _fit(text, limit, url, measure):
    """(fitted text, hard): the text itself if `measure` says it fits, else the longest run of
    whole words that leaves room for an ellipsis, a space and `url`. `hard` is True when not even
    the first word fits and it was cut inside the word. PostError if the result is still over
    the limit, so an over-limit post fails here and never at the API."""
    out, hard = _cut(text, limit, url, measure)
    if measure(out) > limit:
        raise PostError("the fitted text is over the limit")
    return out, hard


def _cut(text, limit, url, measure):
    if measure(text) <= limit:
        return text, False
    suffix = f"{ELLIPSIS} {url}"
    if measure(suffix) > limit:
        raise PostError("the link back alone is over the limit")
    for word in reversed(list(re.finditer(r"\S+", text))):
        body = text[:word.end()]
        if measure(body + suffix) <= limit:
            return body + suffix, False
    cut = min(len(text), limit)
    while cut > 0 and measure(text[:cut].rstrip() + suffix) > limit:
        cut -= 1
    for start, end in find_urls(text):
        if start < cut < end:
            cut = start   # never end inside a link: drop the link whole
    body = text[:cut].rstrip()
    return (body + suffix if body else url), True


def fit(text, limit, url, measure=len):
    """`text` itself if it fits, else the text cut at a word boundary, ending in an ellipsis, a
    space and `url`, within `limit` by `measure`."""
    return _fit(text, limit, url, measure)[0]


_BSKY = {}   # the one session of this run: {"token": ...} or {"error": ...}


def reset_session():
    _BSKY.clear()


def _code(doc):
    """The short error identifier from an XRPC error body, safe to print."""
    code = doc.get("error") if isinstance(doc, dict) else None
    return f": {one_line(code, 60)}" if isinstance(code, str) and code else ""


def _bsky(method, name, *, token=None, body=None, query=None, raw=None, ctype=None):
    """One attempt at one XRPC call. Returns (status, doc): the HTTP status, or 0 when the
    server was unreachable, and the parsed JSON object or None. No redirect is followed, so the
    Authorization header never leaves, and no body is ever printed. `raw` and `ctype` send bytes
    as they are (uploadBlob) instead of a JSON body."""
    url = f"{BLUESKY}/xrpc/{name}"
    if query:
        url += "?" + urllib.parse.urlencode(query)
    headers = {"User-Agent": UA, "Accept": "application/json"}
    data = None
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if raw is not None:
        data = raw
        headers["Content-Type"] = ctype
    elif body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with OPENER.open(req, timeout=TIMEOUT) as r:
            status, raw = r.status, r.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as e:
        status = e.code
        try:
            raw = e.read(4096)
        except (OSError, http.client.HTTPException):
            raw = b""
        finally:
            e.close()
    except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException):
        return 0, None
    try:
        doc = json.loads(raw) if len(raw) <= MAX_BYTES else None
    except (ValueError, RecursionError):
        doc = None
    return status, doc if isinstance(doc, dict) else None


def _login():
    password = os.environ.get("BLUESKY_APP_PASSWORD", "").strip()
    if not password:
        raise PostError("BLUESKY_APP_PASSWORD is not set")
    status, doc = _bsky("POST", "com.atproto.server.createSession",
                        body={"identifier": BLUESKY_HANDLE, "password": password})
    if status != 200:
        raise PostError("bluesky: createSession failed ("
                        + ("unreachable" if status == 0 else f"HTTP {status}{_code(doc)}") + ")")
    jwt = doc.get("accessJwt") if doc else None
    if not isinstance(jwt, str) or not TOKEN_RE.fullmatch(jwt):
        raise PostError("bluesky: createSession returned no usable session")
    if doc.get("did") != BLUESKY_DID:
        raise PostError("bluesky: the session is for a different account than expected")
    return jwt


def bluesky_token():
    """The run's session token. The first call logs in; a failure is cached, so a broken login
    is tried once per run and cannot burn the rate limit."""
    if "error" in _BSKY:
        raise PostError(_BSKY["error"])
    if "token" not in _BSKY:
        try:
            _BSKY["token"] = _login()
        except PostError as e:
            _BSKY["error"] = str(e)
            raise
    return _BSKY["token"]


def _transient(status):
    return status == 0 or status == 429 or status >= 500


# --- Bluesky: the link card -------------------------------------------------------------

class _CardMeta(html.parser.HTMLParser):
    """The few things a card needs from a page: the first content of each of og:title,
    og:description, og:image and meta description, and the text of the first <title>. A meta key
    is its `property`, or its `name` when there is no property. Nothing else is read."""

    WANTED = ("og:title", "og:description", "og:image", "description")

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.meta = {}
        self.title = None
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        if tag == "meta":
            a = {k.lower(): v for k, v in attrs if v is not None}
            key = (a["property"] if "property" in a else a.get("name", "")).strip().lower()
            if key in self.WANTED and key not in self.meta and "content" in a:
                self.meta[key] = a["content"]
        elif tag == "title" and self.title is None:
            self.title = ""
            self._in_title = True

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title:
            self.title += data


def _card_get(url, accept, cap):
    """(final_url, charset, data) for a 200 answer, data being at most cap + 1 bytes, else None.
    Sends only a User-Agent and an Accept header, never a credential, through CARD_OPENER."""
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": accept})
    try:
        with CARD_OPENER.open(req, timeout=CARD_TIMEOUT) as r:
            if r.status != 200:
                return None
            return r.geturl(), r.headers.get_content_charset(), r.read(cap + 1)
    except urllib.error.HTTPError as e:
        e.close()
        return None
    except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException, ValueError):
        return None


def _same_page(url):
    return url.split("#", 1)[0].rstrip("/")


def card_target(note, text):
    """The first link in `text` that is not the note's own permalink, else None."""
    own = _same_page(SITE + note.path)
    for start, end in find_urls(text):
        url = text[start:end]
        if _same_page(url) != own:
            return url
    return None


def _image_type(data):
    """The MIME type a thumb may be sent as, judged by its first bytes and never by a header."""
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _upload_thumb(token, data, mime):
    """One uploadBlob attempt. The blob object for the card, rebuilt from validated fields, or
    None."""
    status, doc = _bsky("POST", "com.atproto.repo.uploadBlob", token=token, raw=data, ctype=mime)
    blob = doc.get("blob") if status == 200 and doc else None
    if not isinstance(blob, dict) or blob.get("$type") != "blob":
        return None
    ref, mt, size = blob.get("ref"), blob.get("mimeType"), blob.get("size")
    link = ref.get("$link") if isinstance(ref, dict) else None
    if (not isinstance(link, str) or not isinstance(mt, str) or not mt.startswith("image/")
            or not isinstance(size, int) or isinstance(size, bool) or not 1 <= size <= BLOB_MAX):
        return None
    return {"$type": "blob", "ref": {"$link": link}, "mimeType": mt, "size": size}


def _card_thumb(note, token, page_url, og_image):
    """The card's thumb blob, or None with one log line saying why."""
    def skip(reason):
        log(f"{note.slug} bluesky: link card without a thumbnail ({reason})")
        return None

    try:
        src = urllib.parse.urljoin(page_url, og_image.strip())
        parts = urllib.parse.urlsplit(src)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            return skip("the image address is not http or https")
        got = _card_get(src, "image/jpeg,image/png,image/webp", BLOB_MAX)
        if got is None:
            return skip("the image did not answer 200")
        data = got[2]
        if len(data) > BLOB_MAX:
            return skip("the image is over 1,000,000 bytes")
        mime = _image_type(data)
        if mime is None:
            return skip("the image is not JPEG, PNG or WebP")
        blob = _upload_thumb(token, data, mime)
        return blob if blob is not None else skip("uploadBlob failed")
    except Exception as e:
        return skip(type(e).__name__)


def link_card(note, text, token):
    """The record's app.bsky.embed.external for the first link in `text` that is not the note's
    own, or None. Best effort: any failure is one log line (slug and a fixed reason or an
    exception's type name, never the link or the page's text) and no card."""
    slug = note.slug
    try:
        target = card_target(note, text)
        if target is None:
            return None
        got = _card_get(target, "text/html,application/xhtml+xml", CARD_PAGE_BYTES)
        if got is None:
            log(f"{slug} bluesky: no link card (the page did not answer 200)")
            return None
        final_url, charset, data = got
        try:
            page = data[:CARD_PAGE_BYTES].decode(charset or "utf-8", errors="replace")
        except LookupError:
            page = data[:CARD_PAGE_BYTES].decode("utf-8", errors="replace")
        meta = _CardMeta()
        meta.feed(page)
        meta.close()
        title = one_line(meta.meta.get("og:title") or meta.title or "", CARD_TITLE_MAX - 1)
        description = one_line(meta.meta.get("og:description") or meta.meta.get("description") or "",
                               CARD_DESC_MAX - 1)
        if not title:
            log(f"{slug} bluesky: no link card (the page has no title)")
            return None
        external = {"uri": target, "title": title, "description": description}
        og_image = meta.meta.get("og:image")
        if og_image:
            thumb = _card_thumb(note, token, final_url, og_image)
            if thumb is not None:
                external["thumb"] = thumb
        else:
            log(f"{slug} bluesky: link card without a thumbnail (the page has no og:image)")
        log(f"{slug} bluesky: link card attached, "
            + ("with a thumbnail" if "thumb" in external else "without a thumbnail"))
        return {"$type": EMBED_EXTERNAL, "external": external}
    except Exception as e:
        log(f"{slug} bluesky: no link card ({type(e).__name__})")
        return None


def post_bluesky(note, text):
    """Make the note's one Bluesky post. Returns {url, uri, posted}. Each attempt asks getRecord
    first: a 200 adopts that post's URI (a prior attempt, or a prior run, already made it, even
    if its answer was lost), a 400 RecordNotFound lets createRecord run, and anything else posts
    nothing. 5xx, 429 and connection errors are retried (TRIES, WAIT apart), and the retry asks
    getRecord again before creating. The record key is the note's own, so no sequence of
    failures can create a second record."""
    token = bluesky_token()
    rkey = tid(note)
    params = {"repo": BLUESKY_DID, "collection": COLLECTION, "rkey": rkey}
    suffix = "/" + rkey
    url = SITE + note.path
    received = text   # the card's target comes from the text before any cut
    text, hard = _fit(text, BLUESKY_LIMIT, url, len)
    record = {"$type": COLLECTION, "text": text, "langs": ["en"]}
    found = facets(text)
    suffix_len = len(f"{ELLIPSIS} {url}")
    if hard and text.endswith(f"{ELLIPSIS} {url}"):
        # A tag cut in half by a hard cut is not the tag the note meant: no facet for it.
        stop = len(text[:-suffix_len].encode("utf-8"))
        found = [f for f in found if not (f["features"][0]["$type"].endswith("#tag")
                                          and f["index"]["byteEnd"] == stop)]
    if found:
        record["facets"] = found
    card = link_card(note, received, token)
    if isinstance(card, dict):
        record["embed"] = card

    def put(record):
        why = "no attempt"
        for attempt in range(TRIES):
            status, doc = _bsky("GET", "com.atproto.repo.getRecord", token=token, query=params)
            if status == 200:
                uri = doc.get("uri") if doc else None
                if not isinstance(uri, str) or not uri.endswith(suffix):
                    raise PostError("bluesky: getRecord returned no matching uri")
                break
            if status == 400 and doc and doc.get("error") == "RecordNotFound":
                now = utcnow()
                record["createdAt"] = now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"
                status, doc = _bsky("POST", "com.atproto.repo.createRecord", token=token, body={
                    "repo": BLUESKY_DID, "collection": COLLECTION, "rkey": rkey, "record": record})
                if status == 200:
                    uri = doc.get("uri") if doc else None
                    if not isinstance(uri, str) or not uri.endswith(suffix):
                        raise PostError("bluesky: createRecord returned no matching uri")
                    break
                if not _transient(status):
                    msg = f"bluesky: createRecord HTTP {status}{_code(doc)}"
                    raise (_CardRejected if status == 400 and "embed" in record else PostError)(msg)
                why = "unreachable" if status == 0 else f"HTTP {status}"
            elif _transient(status):
                why = "getRecord " + ("unreachable" if status == 0 else f"HTTP {status}")
            else:
                raise PostError(f"bluesky: getRecord HTTP {status}{_code(doc)}")
            if attempt < TRIES - 1:
                time.sleep(WAIT)
        else:
            raise PostError(f"bluesky: failed ({why}) after {TRIES} tries")
        return uri

    try:
        uri = put(record)
    except _CardRejected:
        # The PDS wrote nothing and the card is the likely cause. Same key, and getRecord is
        # asked first again, so this pass adopts any record the first one made: never a second.
        log(f"{note.slug} bluesky: the PDS refused the link card; posting without it")
        del record["embed"]
        uri = put(record)
    return {"url": BLUESKY_WEB + rkey, "uri": uri,
            "posted": utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")}


POSTERS = {"mastodon": post_mastodon, "bluesky": post_bluesky}
LIMITS = {"mastodon": (MASTODON_LIMIT, mastodon_length), "bluesky": (BLUESKY_LIMIT, len)}


def record(state, note, platform, rec):
    """Make one success durable: update the document, write it atomically, commit it alone and
    push (on a rejection, pull --rebase and push again, PUSH_TRIES times), then tell the
    workflow. Raises RecordError, carrying what a human needs to commit it by hand, on any
    failure."""
    state["notes"].setdefault(note.path, {})[platform] = rec

    def fail(why):
        raise RecordError(note.path, platform, rec["url"], why)

    try:
        write_state(STATE, state)
    except OSError as e:
        fail(f"could not write the state file ({type(e).__name__})")
    rel = os.path.relpath(STATE, ROOT)
    if git("add", "--", rel).returncode != 0:
        fail("git add failed")
    msg = f"chore(notes): record {platform} syndication for {note.slug}"
    if git("commit", "-m", msg, "--", rel, ident=True).returncode != 0:
        fail("git commit failed")
    why = "git push failed"
    for attempt in range(PUSH_TRIES):
        if git("push", REMOTE, f"HEAD:{BRANCH}").returncode == 0:
            break
        pulled = git("pull", "--rebase", REMOTE, BRANCH, ident=True)
        if pulled.returncode != 0:
            if rebase_in_progress():
                git("rebase", "--abort")
                fail("the rebase conflicted on the state file and was aborted")
            why = "git push failed and the pull failed"
        else:
            # Someone else's commit may now sit under ours. Our in-memory document predates it,
            # and the next record writes from memory, so take the merged file as the truth.
            try:
                merged = load_state(STATE)
            except StateError:
                fail("the rebase left an unreadable state file")
            if platform not in merged["notes"].get(note.path, {}):
                fail("the rebase dropped the new record")
            state.clear()
            state.update(merged)
        if attempt < PUSH_TRIES - 1:
            time.sleep(PUSH_WAIT)
    else:
        fail(f"{why} after {PUSH_TRIES} tries")
    gh_output(recorded="true")


# --- commands ---------------------------------------------------------------------------

def cmd_check():
    try:
        notes = load_notes(NOTES)
        state = load_state(STATE)
    except (NoteError, StateError) as e:
        log(f"FAILED: {e}")
        annotate("error", e)
        return 1
    due = pending(notes, state, utcnow())
    if not due:
        log("nothing due")
        gh_output(pending="false", deploy="false")
        return 0
    live = all(fetch(SITE + note.path) is not None for note, _ in due)
    log(f"{len(due)} due, {'live' if live else 'not all live: a deploy is needed'}")
    gh_output(pending="true", deploy="false" if live else "true")
    return 0


def cmd_post():
    dry = os.environ.get("DRY_RUN") == "1"
    reset_session()
    try:
        if not dry:
            pull_main()
        notes = load_notes(NOTES)
        state = load_state(STATE)
    except (GitError, NoteError, StateError) as e:
        log(f"FAILED: {e}")
        annotate("error", e)
        return 1
    failed = timed_out = False
    # Computed here, never trusted from `check`: the checkout may have moved since.
    for note, platforms in pending(notes, state, utcnow()):
        try:
            # After one page has timed out, later notes get a single try, so the job cannot
            # spend its whole timeout waiting on pages that are not coming.
            text = wait_live(note, 1 if timed_out else LIVE_TRIES)
        except PostError as e:
            log(f"FAILED: {e}")
            annotate("error", e)
            failed = True
            continue
        if text is None:
            timed_out = failed = True
            log(f"FAILED: {note.path} is not live")
            annotate("error", f"{note.path} never went live; nothing was posted")
            continue
        text = with_link(note, text)
        for platform in platforms:
            if platform in state["notes"].get(note.path, {}):
                continue  # a rebase brought in another run's record for it
            if dry:
                limit, measure = LIMITS[platform]
                try:
                    fitted = fit(text, limit, SITE + note.path, measure)
                except PostError as e:
                    log(f"FAILED: {note.slug} {platform}: {e}")
                    failed = True
                    continue
                log(f"dry run: {note.slug} {platform}: would post {len(fitted)} characters "
                    f"({measure(fitted)} of {limit} counted, "
                    f"{'cut with a link back' if fitted != text else 'whole'})")
                continue
            try:
                rec = POSTERS[platform](note, text)
            except PostError as e:
                log(f"FAILED: {note.slug} {platform}: {e}")
                annotate("error", f"{note.path} {platform}: {e}")
                failed = True
                continue
            try:
                record(state, note, platform, rec)
            except RecordError as e:
                # Posting further with no way to record is the double post: stop now.
                log(f"FAILED: {note.slug} {platform}: posted but not recorded ({e.why})")
                annotate("error", f"POSTED BUT NOT RECORDED: {e.note} {e.platform} {e.url} "
                                  f"({e.why}). Add it to data/syndication.json by hand.")
                return 1
            log(f"{note.slug} {platform}: posted and recorded")
    return 1 if failed else 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    if len(argv) != 1 or argv[0] not in ("check", "post"):
        print("usage: syndicate-notes.py check|post", file=sys.stderr)
        return 2
    return {"check": cmd_check, "post": cmd_post}[argv[0]]()


if __name__ == "__main__":
    sys.exit(main())
