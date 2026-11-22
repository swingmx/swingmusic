"""
Collectives: several artists shown together as one artist.

A collective lives in the artist store as an ordinary entry whose tracks and
albums are the union of its members', so every artist code path serves it.
"""

import json
import logging
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

from swingmusic.db.userdata import FavoritesTable
from swingmusic.lib import artistimages
from swingmusic.models import Artist
from swingmusic.settings import Paths
from swingmusic.store.artists import ArtistMapEntry, ArtistStore
from swingmusic.store.plays import PlayStats, PlayStore
from swingmusic.store.tracks import TrackStore

log = logging.getLogger(__name__)

SIZE = artistimages.IMAGE_SIZE
GAP = 4
HALF = (SIZE - GAP) // 2

# tile boxes as (left, top, width, height), by member count
LAYOUTS = {
    1: [(0, 0, SIZE, SIZE)],
    2: [(0, 0, HALF, SIZE), (HALF + GAP, 0, HALF, SIZE)],
    3: [(0, 0, HALF, SIZE), (HALF + GAP, 0, HALF, HALF), (HALF + GAP, HALF + GAP, HALF, HALF)],
    4: [(x, y, HALF, HALF) for y in (0, HALF + GAP) for x in (0, HALF + GAP)],
}


def render_grid(members: list[str], with_count: bool = True) -> Image.Image:
    """
    Returns the members' images tiled into one square. Past four members, the
    fourth tile is dimmed and shows how many members are not pictured.
    """
    canvas = Image.new("RGB", (SIZE, SIZE), "#111111")
    boxes = LAYOUTS[min(len(members), 4)]

    for (left, top, width, height), member in zip(boxes, members):
        try:
            with Image.open(artistimages.image_files(member)[0][0]) as img:
                tile = ImageOps.fit(img.convert("RGB"), (width, height), Image.Resampling.LANCZOS)
        except OSError:
            tile = Image.new("RGB", (width, height), "#2c2c2e")

        canvas.paste(tile, (left, top))

    if len(members) > 4:
        left, top, width, height = boxes[3]
        dim = Image.new("RGB", (width, height), "#000000")
        canvas.paste(Image.blend(canvas.crop((left, top, left + width, top + height)), dim, 0.6), (left, top))

        if with_count:
            ImageDraw.Draw(canvas).text(
                (left + width / 2, top + height / 2),
                f"+{len(members) - 3}",
                fill="#ffffff",
                anchor="mm",
                font=ImageFont.load_default(size=height // 3),
            )

    return canvas


class Collectives:
    """
    Collectives as {hash: {"name", "members", "custom_image", "grid"}}, saved in the config dir.
    """

    items: dict[str, dict] = {}

    @staticmethod
    def path() -> Path:
        return Paths().config_dir / "artist_collectives.json"

    @classmethod
    def load(cls):
        try:
            data = json.loads(cls.path().read_text(encoding="utf-8"))
        except FileNotFoundError:
            data = {}
        except (OSError, ValueError) as e:
            log.warning("could not read %s: %s", cls.path(), e)
            data = {}

        cls.items = data if isinstance(data, dict) else {}

    @classmethod
    def save(cls):
        cls.path().write_text(json.dumps(cls.items, indent=4, ensure_ascii=False), encoding="utf-8")

    @classmethod
    def members(cls, artisthash: str) -> list[str] | None:
        """
        Returns the collective's members that are in the library, or None if it is not a collective.
        """
        record = cls.items.get(artisthash)
        if record is None:
            return None

        return [m for m in record["members"] if m in ArtistStore.artistmap]

    @classmethod
    def containing(cls, artisthash: str) -> list[str]:
        return [h for h, record in cls.items.items() if artisthash in record["members"]]

    @classmethod
    def build(cls, artisthash: str) -> ArtistMapEntry:
        """
        Creates the collective's artist store entry from its members' entries.
        """
        entries = [ArtistStore.artistmap[m] for m in cls.members(artisthash) or []]
        trackhashes: set[str] = set().union(*(e.trackhashes for e in entries))
        albumhashes: set[str] = set().union(*(e.albumhashes for e in entries))
        genres = list({g["genrehash"]: g for e in entries for g in e.artist.genres}.values())

        artist = Artist(
            name=cls.items[artisthash]["name"],
            albumcount=len(albumhashes),
            artisthash=artisthash,
            created_date=min((e.artist.created_date for e in entries), default=0),
            date=min((e.artist.date for e in entries), default=0),
            duration=sum(t.duration for t in TrackStore.get_tracks_by_trackhashes(trackhashes)),
            genres=genres,
            genrehashes=" ".join(g["genrehash"] for g in genres),
            trackcount=len(trackhashes),
            extra={},
        )

        old = ArtistStore.artistmap.get(artisthash)
        if old is not None:
            artist.image, artist.color, artist.blurhash = old.artist.image, old.artist.color, old.artist.blurhash
            artist.fav_userids = old.artist.fav_userids

        return ArtistMapEntry(artist=artist, albumhashes=albumhashes, trackhashes=trackhashes)

    @classmethod
    def apply(cls):
        """
        Puts every collective into the artist store, from its members' current entries.
        """
        groups: dict[str, set[str]] = {}

        for artisthash, record in cls.items.items():
            ArtistStore.artistmap[artisthash] = cls.build(artisthash)

            for member in record["members"]:
                groups.setdefault(member, set()).add(artisthash)

        PlayStore.groups = groups

    @classmethod
    def sync_plays(cls, artisthash: str):
        """
        Sets every user's play stats for the collective to the total of its tracks.
        """
        trackhashes = ArtistStore.artistmap[artisthash].trackhashes

        for user in PlayStore.stats.values():
            total = PlayStats()
            for plays in filter(None, map(user.get("track", {}).get, trackhashes)):
                total.add(plays.playduration, plays.lastplayed, plays.playcount)

            user.get("artist", {}).pop(artisthash, None)
            if total.playcount:
                user.setdefault("artist", {})[artisthash] = total

    @classmethod
    def put(cls, artisthash: str, name: str | None = None, members: list[str] | None = None):
        """
        Creates the collective, or updates its name or members.
        """
        record = cls.items.setdefault(artisthash, {"name": "", "members": []})
        if name:
            record["name"] = name
        if members is not None:
            record["members"] = members

        cls.save()
        cls.apply()
        cls.sync_plays(artisthash)

    @classmethod
    def remove(cls, artisthash: str):
        """
        Deletes the collective with its image, play stats and favorites. Its members are untouched.
        """
        cls.items.pop(artisthash, None)
        cls.save()
        cls.apply()

        ArtistStore.artistmap.pop(artisthash, None)
        for user in PlayStore.stats.values():
            user.get("artist", {}).pop(artisthash, None)

        for path, _ in artistimages.image_files(artisthash):
            path.unlink(missing_ok=True)

        FavoritesTable.remove_item({"hash": artisthash, "type": "artist"})

    @classmethod
    def replace_member(cls, source: str, target: str):
        """
        Swaps a merged artist for its target in every collective.
        """
        hashes = cls.containing(source)

        for artisthash in hashes:
            record = cls.items[artisthash]
            record["members"] = list(dict.fromkeys(target if m == source else m for m in record["members"]))

        if hashes:
            cls.save()

        cls.apply()
        for artisthash in hashes:
            cls.sync_plays(artisthash)

    @classmethod
    def refresh_image(cls, artisthash: str, use_grid: bool = False):
        """
        Redraws the collective's member grid if its members or their images changed.
        A custom image is kept unless `use_grid` is set.
        """
        record = cls.items[artisthash]
        if use_grid:
            record["custom_image"] = False
        if record.get("custom_image"):
            return

        members = cls.members(artisthash) or []
        files = [artistimages.image_files(m)[0][0] for m in members]
        signature = "|".join(f"{m}:{f.stat().st_mtime_ns if f.exists() else 0}" for m, f in zip(members, files))
        entry = ArtistStore.artistmap[artisthash]

        if not members or (signature == record.get("grid") and "?v=" in entry.artist.image):
            return

        artistimages.save_square(render_grid(members), entry, small=render_grid(members, with_count=False))
        record["grid"] = signature
        cls.save()

    @classmethod
    def refresh_images(cls, member: str | None = None):
        """
        Redraws the stale grids of every collective, or of those containing `member`.
        """
        for artisthash in list(cls.items) if member is None else cls.containing(member):
            try:
                cls.refresh_image(artisthash)
            except OSError:
                log.exception("Could not draw the image of collective %s", artisthash)
