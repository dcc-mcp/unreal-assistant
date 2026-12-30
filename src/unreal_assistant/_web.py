"""One reviewed ZIP contract for the UE 4.18 builder and UE 5 packaged dock."""

import hashlib
import io
import re
import stat
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from typing import NamedTuple


class WebRelease(NamedTuple):
    version: str
    sha256: str

    @property
    def filename(self):
        return f"dcc-assistant-web-{self.version}.zip"


HANDOFF = WebRelease(
    "0.1.1", "1bf9693a9fd971499b52313561ef4fd1358c7122b7d63d7e6197fe7e024b7a2f"
)
_LEGACY = WebRelease("0.1.0", "11b3018e1251218a355ab3ef6ded7e3ac9701762fc336c629fa2af58ee6892f2")
STREAM = WebRelease(
    "0.1.3", "0be873bd9c1d5becd4339439bac81d52848948811716697ebc82cb3dd665c58f"
)
WORKSPACE = WebRelease(
    "0.1.4", "8c592159d74a75b031f5ae426ba5d88dbab0b13b3945d411d580aaa486d3a937"
)
UNIFIED = WebRelease(
    "0.1.5", "359c3cb7a74d47ee159374e0f22d1c0b0f08036abfe11e4f459546f80b050c6b"
)
_PREFERENCES = WebRelease(
    "0.1.6", "95dbde75099682510d2cd11c6620d0e7527b91401cb42843efcd708fbd710f6a"
)
LINKED = WebRelease(
    "0.1.6", "a2ac5e8b8977a4d7b725f7b0d23a842dea64330e5878e9e6d2276ee7c07ee3b1"
)
FOCUS = WebRelease(
    "0.1.7", "e0e6b2c33a9afd1be4de3e3f3cd2180939fb0ac97b01d63f7a593f7025c50d2c"
)
# dcc-mcp/dcc-assistant PR #27, d79f0dee4a9ef60b0bf280c26c6a8830b7156e39
# Review run 52506511721. A locally rebuilt 0.1.8 is not a release input.
WORKBENCH = WebRelease(
    "0.1.8", "976abd481dcc66cc652efa49401c74e8172f28f460f4f34f392b7a000e924e30"
)
# PR #29, 6051ebb1a6acea158c788ea6629caa56cb124169, review run 52538812930.
RECONNECT = WebRelease(
    "0.1.9", "9c428e08c660a0ed0952e525ff530ca19ea87f9d583ca8ff61232651e645c6fe"
)
# Main push 52565377619, 6ee604a52aa54ee120a90d27cb75b673bc233dd3.
# PR #29 head 070343120231ea34cacb89b201ab52dde9dcd482. Only the main archive is pinned.
LINKS = WebRelease(
    "0.1.10", "c417708a7f2c1d30cb59cce274f2eb8d07c454e9d4ba8a3eb2eec379868fa241"
)
# Reviewed dcc-assistant pull request 33. Workflow 52616934169 built merge
# cc46d01750b7b80f6efe3b2d9a30de29dee1f5d4 from head ed455f5.
CURRENT = WebRelease(
    "0.1.11", "4ba4a5cc1c541926db4e7aa1d2cbd92a4133796758f3921d9fc2af4d03cb88e0"
)
WEB_RELEASE = CURRENT
DEFERRED_RELEASES = (FOCUS, WORKBENCH, RECONNECT, LINKS, CURRENT)
_DEFERRED_NAMES = frozenset(release.filename for release in DEFERRED_RELEASES)
_LARGE = {
    LINKS: (19_909_098, 112, 21_847_436),
    CURRENT: (19_909_893, 112, 21_849_197),
    RECONNECT: (19_908_080, 112, 21_844_254),
    WORKBENCH: (19_907_723, 112, 21_843_167),
    FOCUS: (19_899_875, 112, 21_816_988),
    _PREFERENCES: (19_658_046, 110, 20_731_011),
    LINKED: (19_887_579, 112, 21_773_274),
    UNIFIED: (19_657_328, 110, 20_729_031),
    STREAM: (19_050_347, 110, 20_075_293),
    WORKSPACE: (19_053_200, 110, 20_084_752),
}
_RELEASES = {
    release.filename: release for release in (HANDOFF, _LEGACY, *_LARGE)
    if release != _PREFERENCES
}
RELEASE_VERSIONS = tuple(sorted(
    (pin.version for pin in _RELEASES.values()), key=lambda value: tuple(map(int, value.split(".")))
))
MAX_ARCHIVE = 8 * 1024 * 1024
_MAX_UNPACKED = 32 * 1024 * 1024
_RESERVED = re.compile(r"(?:aux|con|nul|prn|com[0-9]|lpt[0-9])(?:\.|$)", re.IGNORECASE)
_REQUIRED = {"index.html", "host.js", "LICENSE", "NOTICE", "legal/THIRD-PARTY-NOTICES.txt"}


def web_release(archive, expected=None):
    """Select a pin by exact filename. A caller can constrain it, never replace it."""
    name = Path(archive).name
    release = _RELEASES.get(name)
    if release is None or (expected is not None and name != expected.filename):
        raise ValueError("Unexpected Assistant release filename")
    # The older SDK and the run-input build share a filename. Only an explicit
    # reviewed pin may select the previous build. Never infer it from ZIP contents.
    if expected == _PREFERENCES:
        return _PREFERENCES
    if expected is not None and release.sha256 != expected.sha256:
        raise ValueError("Assistant release SHA-256 mismatch")
    return release


class _Entry(HTMLParser):
    def __init__(self):
        super().__init__()
        self.modules = []
        self.styles = []
        self.references = []

    def handle_starttag(self, tag, attrs):
        if tag == "base":
            raise ValueError("Assistant entry cannot redirect its asset base")
        self.references.extend(value for name, value in attrs if name in ("src", "href"))
        props = dict(attrs)
        if tag == "script" and props.get("type") == "module":
            self.modules.append(props.get("src"))
        if tag == "link" and props.get("rel") == "stylesheet":
            self.styles.append(props.get("href"))


def entry_styles(files):
    """Return local stylesheet paths in the order declared by the reviewed entry."""
    entry = _Entry()
    entry.feed(files["index.html"].decode("utf-8"))
    entry.close()
    if (
        not entry.modules
        or not entry.styles
        or any(not ref or not ref.startswith("./assets/") for ref in entry.modules + entry.styles)
        or any(
            not ref or not ref.startswith("./") or not files.get(ref[2:])
            for ref in entry.references
        )
    ):
        raise ValueError("Missing or nonlocal Assistant entry assets or stylesheet")
    return [ref[2:] for ref in entry.styles]


def _require_entry(files):
    if any(not files.get(name) for name in _REQUIRED):
        raise ValueError("Incomplete Assistant release")
    return entry_styles(files)


def _sdk_release(archive, expected):
    """Resolve the active SDK release without accessing the archive on Slate."""
    try:
        from dcc_assistant_host import bundle, motion_archive
    except ImportError as exc:
        raise ValueError("Assistant archive size is too large for this SDK") from exc
    pin = bundle.PIN
    if type(pin) is not bundle.Release or (expected is not None and expected is not pin):
        raise ValueError("Assistant archive size is too large or has the wrong SDK pin")
    if pin == motion_archive.MOTION:
        size = motion_archive.SIZE
    elif pin in _LARGE:
        size = _LARGE[pin][0]
    else:
        raise ValueError("Assistant archive size is too large for this SDK")
    if archive.name != pin.filename:
        raise ValueError("Unexpected Assistant archive name or size")
    return pin, size


def _installed_pin(archive, expected):
    pin, size = _sdk_release(archive, expected)
    if archive.stat().st_size != size:
        raise ValueError("Unexpected Assistant archive name or size")
    return pin


def resolve_dock_request(archive, expected=None):
    """The focus worker checks size, digest and inventory before reflection."""
    if archive.name in _DEFERRED_NAMES:
        pin, _ = _sdk_release(archive, expected)
        return pin
    return dock_release(archive, expected)


def dock_release(archive, expected=None):
    """The SDK launcher may omit the release when opening its own kit."""
    archive = Path(archive)
    web_release(archive)  # Reject unrecognized names before any filesystem access.
    if archive.name in _DEFERRED_NAMES or archive.stat().st_size > MAX_ARCHIVE:
        return _installed_pin(archive, expected)
    return web_release(archive, expected)


def _read_members(data):
    files = {}
    seen = set()
    with zipfile.ZipFile(io.BytesIO(data)) as package:
        entries = package.infolist()
        if len(entries) > 512 or sum(item.file_size for item in entries) > _MAX_UNPACKED:
            raise ValueError("Assistant archive exceeds resource limits")
        for item in entries:
            name = item.filename
            if (
                name != item.orig_filename
                or len(name) > 240
                or name.lower() in seen
                or stat.S_IFMT(item.external_attr >> 16) not in (0, stat.S_IFREG)
                or any(
                    not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", part)
                    or part.endswith(".")
                    or _RESERVED.match(part)
                    for part in name.split("/")
                )
            ):
                raise ValueError("Invalid or duplicate Windows asset name")
            seen.add(name.lower())
            files[name] = package.read(item)
    return files


def _read_reviewed(archive, release, limit):
    with archive.open("rb") as source:
        data = source.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Assistant archive size is too large")
    digest = hashlib.sha256(data).hexdigest()
    if release is not None and digest != release.sha256:
        raise ValueError("Assistant archive digest (SHA-256) mismatch")
    files = _read_members(data)
    return digest, files, _require_entry(files)


def verify_release(archive, expected=None):
    """Offline builder only. Authenticate a reviewed source ZIP before generating native pins."""
    archive = Path(archive)
    release = web_release(archive, expected)
    if release not in _LARGE:
        return _read_reviewed(archive, release, MAX_ARCHIVE)
    size, count, expanded = _LARGE[release]
    if archive.stat().st_size != size:
        raise ValueError("Unexpected Assistant archive size")
    digest, files, styles = _read_reviewed(archive, release, size)
    if len(files) != count or sum(map(len, files.values())) != expanded:
        raise ValueError("Unexpected Assistant archive inventory")
    return digest, files, styles


def read_build_inputs(archive, release):
    """Only the builder's own large pins can use the SDK-independent verifier."""
    if any(release is pin for pin in _LARGE):
        return verify_release(archive, release)
    # An installed SDK pin must still pass that SDK's per-member checks.
    return read_archive(archive, release)


def read_archive(archive, release):
    """Hash and decompress the same bytes. A missing pin is for inspection only."""
    archive = Path(archive)
    if release is not None and archive.name != release.filename:
        raise ValueError("Unexpected Assistant release filename")
    if archive.name in _DEFERRED_NAMES or archive.stat().st_size > MAX_ARCHIVE:
        if release is None:
            raise ValueError("Assistant archive size is too large")
        pin = _installed_pin(archive, release)
        from dcc_assistant_host.motion_archive import read_pinned

        files = read_pinned(archive, pin)
        return pin.sha256, files, _require_entry(files)
    if release is not None:
        release = web_release(archive, release)
    return _read_reviewed(archive, release, MAX_ARCHIVE)
