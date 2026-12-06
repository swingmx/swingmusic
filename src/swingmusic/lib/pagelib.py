import json
import logging
import time
from pathlib import Path
from typing import Any, BinaryIO

from PIL import Image

from swingmusic.db.userdata import CollectionTable
from swingmusic.lib import artistimages
from swingmusic.lib.albumslib import sort_by_track_no
from swingmusic.lib.collectives import render_grid
from swingmusic.lib.colorlib import get_blurhash
from swingmusic.lib.coverart import find_best_cover
from swingmusic.models.track import Track
from swingmusic.settings import Paths
from swingmusic.store.tracks import TrackStore
from swingmusic.serializers.album import serialize_for_card
from swingmusic.serializers.artist import serialize_for_card as serialize_artist
from swingmusic.store.albums import AlbumStore
from swingmusic.store.artists import ArtistStore
from swingmusic.utils.hashing import create_hash

log = logging.getLogger(__name__)


def validate_page_items(items: list[dict[str, str]], existing: list[dict[str, str]]):
    """
    Validate the items in a page before adding them to the database.
    """
    validated: list[dict[str, str]] = []
    indexed = set(create_hash(json.dumps(item)) for item in existing)

    for item in items:
        if create_hash(json.dumps(item)) in indexed:
            continue

        if item["type"] == "album":
            album = AlbumStore.albummap.get(item["hash"])

            if album is not None:
                validated.append(item)
        elif item["type"] == "artist":
            artist = ArtistStore.artistmap.get(item["hash"])

            if artist is not None:
                validated.append(item)
        else:
            raise ValueError(f"Invalid item type: {item['type']}")

    return validated


def remove_page_items(existing: list[dict[str, str]], item: dict[str, str]):
    return [
        i
        for i in existing
        if create_hash(json.dumps(i)) != create_hash(json.dumps(item))
    ]


def recover_page_items(items: list[dict[str, str]], for_homepage: bool = False):
    """
    Recover the items in a page.
    """
    recovered: list[dict[str, Any]] = []

    for item in items:
        if item["type"] == "album":
            album = AlbumStore.albummap.get(item["hash"])

            if album is not None:
                item = serialize_for_card(album.album)

                if for_homepage:
                    del item["type"]
                    item = {"item": item, "type": "album"}

                recovered.append(item)
        elif item["type"] == "artist":
            artist = ArtistStore.artistmap.get(item["hash"])

            if artist is not None:
                item = serialize_artist(artist.artist)

                if for_homepage:
                    del item["type"]
                    item = {"item": item, "type": "artist"}

                recovered.append(item)

    recovered.reverse()
    return recovered


def collection_card(collection: dict[str, Any]) -> dict[str, Any]:
    """
    A collection as a card: its image, name and how many albums and artists it holds.
    """
    extra = collection["extra"] or {}
    items = collection["items"]

    return {
        "id": collection["id"],
        "name": collection["name"],
        "image": extra.get("image"),
        "blurhash": extra.get("blurhash"),
        "album_count": sum(i["type"] == "album" and i["hash"] in AlbumStore.albummap for i in items),
        "artist_count": sum(i["type"] == "artist" and i["hash"] in ArtistStore.artistmap for i in items),
    }


def _trackhashes(item: dict[str, str]) -> set[str]:
    store = AlbumStore.albummap if item["type"] == "album" else ArtistStore.artistmap
    entry = store.get(item["hash"])
    return entry.trackhashes if entry is not None else set()


def _ordered(trackhashes: set[str]) -> list[Track]:
    tracks = sort_by_track_no(_tracks(trackhashes))
    return sorted(tracks, key=lambda t: t.albumhash)


def _tracks(trackhashes) -> list[Track]:
    groups = (TrackStore.trackhashmap.get(h) for h in trackhashes)
    return [group.get_best() for group in groups if group]


def collection_tracks(items: list[dict[str, str]]) -> list[Track]:
    """
    Returns the tracks of every item, in item order, each track once.
    """
    tracks: dict[str, Track] = {}

    for item in reversed(items):
        for track in _ordered(_trackhashes(item)):
            tracks.setdefault(track.trackhash, track)

    return list(tracks.values())


def collection_image_path(collection_id: int):
    return Paths().img_path / "collections" / f"{collection_id}.webp"


def _tile(item: dict[str, str]):
    if item["type"] == "artist":
        return artistimages.image_files(item["hash"])[0][0]

    entry = AlbumStore.albummap.get(item["hash"])
    name, _, pathhash = (entry.album.image if entry else "missing").partition("?pathhash=")
    thumb = Paths().lg_thumb_path / name
    if thumb.exists() or not pathhash:
        return thumb

    # an album without an embedded cover is shown with its folder's image
    track = next((t for t in _tracks(entry.trackhashes) if t.pathhash == pathhash), None)
    return (track and find_best_cover(Path(track.folder))) or thumb


def _save_image(collection: dict[str, Any], image: Image.Image, extra: dict[str, Any]):
    path = collection_image_path(collection["id"])
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path, "webp")

    collection["extra"] = CollectionTable.merge_extra(
        collection["id"],
        {**extra, "image": f"{path.name}?v={int(time.time())}", "blurhash": get_blurhash(path)},
    )


def save_collection_image(collection: dict[str, Any], file: BinaryIO):
    """
    Saves `file` as the collection's image, in place of its item grid.

    Raises `PIL.UnidentifiedImageError` if `file` is not an image.
    """
    with Image.open(file) as img:
        square = artistimages.crop_square(img)

    _save_image(collection, square, {"custom_image": True})


def refresh_collection_image(collection: dict[str, Any], use_grid: bool = False):
    """
    Redraws the collection's item grid if its items or their images changed.
    A custom image is kept unless `use_grid` is set.
    """
    extra = collection["extra"] or {}
    if extra.get("custom_image") and not use_grid:
        return

    items = [i for i in reversed(collection["items"]) if i["type"] in ("album", "artist")]
    files = [_tile(item) for item in items[:4]]
    signature = f"{len(items)}|" + "|".join(
        f"{f.name}:{f.stat().st_mtime_ns if f.exists() else 0}" for f in files
    )

    if not files or (signature == extra.get("grid") and not extra.get("custom_image")):
        return

    # the grid only counts the items past the fourth
    files += [Path()] * (len(items) - len(files))
    _save_image(collection, render_grid(files), {"custom_image": False, "grid": signature})


def refresh_collection_images(artisthash: str | None = None):
    """
    Redraws the stale grids of every collection, or of those holding the artist.
    """
    for collection in list(CollectionTable.get_all_users()):
        if artisthash and not any(i["hash"] == artisthash for i in collection["items"]):
            continue

        try:
            path = collection_image_path(collection["id"])
            if not (collection["extra"] or {}).get("blurhash") and path.exists():
                collection["extra"] = CollectionTable.merge_extra(collection["id"], {"blurhash": get_blurhash(path)})

            refresh_collection_image(collection)
        except OSError:
            log.exception("Could not draw the image of collection %s", collection["id"])
