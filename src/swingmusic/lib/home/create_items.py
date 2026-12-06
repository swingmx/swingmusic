import os
import pathlib
from swingmusic.db.userdata import CollectionTable, PlaylistTable
from swingmusic.lib.home import find_mix
from swingmusic.lib.home.recentlyadded import get_recently_added_playlist
from swingmusic.lib.home.recentlyplayed import get_recently_played_playlist
from swingmusic.models.logger import TrackLog
from swingmusic.store.albums import AlbumStore
from swingmusic.store.artists import ArtistStore
from swingmusic.store.tracks import TrackStore


def _classical_home():
    """
    The classical home module when classical support is on, else None.
    """
    try:
        from swingmusic.config import UserConfig
        from swingmusic.premium import classical_available

        if not classical_available():
            return None
        from swingmusic.premium.classical import home

        return home
    except Exception:  # noqa: BLE001
        return None


def _classical_work(workhash: str | None) -> bool:
    home = _classical_home()
    try:
        return bool(home and workhash and home.ClassicalStore.workmap.get(workhash))
    except Exception:  # noqa: BLE001
        return False


def _classical_person(hash_: str | None) -> bool:
    home = _classical_home()
    try:
        return bool(home and hash_ and home.person_card(hash_))
    except Exception:  # noqa: BLE001
        return False


def _track_albumhash(trackhash: str) -> str | None:
    group = TrackStore.trackhashmap.get(trackhash)
    return group.tracks[0].albumhash if group and group.tracks else None


def create_items(entries: list[TrackLog], limit: int, userid: int | None = None):
    """
    `userid` is whose items these are, for callers outside a request.


    TODO: rework so that returns a dict with
    {
        "recently_played": ...,
        "artist_mixes_for_you": ...
    }
    also keep in mind that the web-ui is beeing translated.
    """
    custom_playlists = [
        {"name": "recentlyadded", "handler": get_recently_added_playlist},
        {"name": "recentlyplayed", "handler": get_recently_played_playlist},
    ]

    items = []
    added = set()

    for entry in entries:
        if len(items) >= limit:
            break

        if entry.source in added:
            continue

        added.add(entry.source)

        if entry.type == "mix":
            if not entry.type_src:
                continue

            splits = entry.type_src.split(".")

            try:
                mixid = splits[0]
                sourcehash = splits[1]
            except IndexError:
                continue

            # INFO: Get mix from homepage store
            mix = find_mix(mixid, sourcehash, userid)
            if not mix:
                continue

            items.append(
                {
                    "type": "mix",
                    "hash": entry.type_src,
                    "timestamp": entry.timestamp,
                }
            )
            continue

        if entry.type == "album":
            album = AlbumStore.albummap.get(entry.type_src)

            if album is None:
                continue

            item = {
                "type": "album",
                "hash": entry.type_src,
                "timestamp": entry.timestamp,
            }

            items.append(item)
            continue

        if entry.type == "artist":
            artist = ArtistStore.artistmap.get(entry.type_src)

            if artist is None and not _classical_person(entry.type_src):
                continue

            items.append(
                {
                    "type": "artist",
                    "hash": entry.type_src,
                    "timestamp": entry.timestamp,
                }
            )

            continue

        if entry.type == "work":
            if not _classical_work(entry.type_src):
                continue

            items.append(
                {
                    "type": "work",
                    "hash": entry.type_src,
                    "timestamp": entry.timestamp,
                    "albumhash": _track_albumhash(entry.trackhash),
                }
            )
            continue

        if entry.type == "folder":
            folder = entry.type_src

            if not folder:
                continue

            if not folder.endswith("/"):
                folder += "/"

            is_home_dir = entry.type_src == "$home"

            if is_home_dir:
                folder = os.path.expanduser("~")

            if not pathlib.Path(folder).exists():
                continue

            item = {
                "type": "folder",
                "hash": folder,
                "timestamp": entry.timestamp,
            }

            items.append(item)
            continue

        if entry.type == "playlist":
            is_custom = entry.type_src in [i["name"] for i in custom_playlists]

            if is_custom:
                items.append(
                    {
                        "type": "playlist",
                        "hash": entry.type_src,
                        "timestamp": entry.timestamp,
                        "is_custom": True,
                    }
                )
                continue

            playlist = PlaylistTable.get_by_id(entry.type_src, userid)
            if playlist is None:
                continue

            item = {
                "type": "playlist",
                "hash": entry.type_src,
                "timestamp": entry.timestamp,
            }

            items.append(item)
            continue

        if entry.type == "collection":
            if not (entry.type_src or "").isdigit():
                continue

            if CollectionTable.get_by_id(int(entry.type_src), userid) is None:
                continue

            items.append(
                {
                    "type": "collection",
                    "hash": entry.type_src,
                    "timestamp": entry.timestamp,
                }
            )
            continue

        if entry.type == "favorite":
            items.append(
                {
                    "type": "favorite",
                    "hash": "favorite",
                    "timestamp": entry.timestamp,
                }
            )
            continue

        if entry.type == "library":
            items.append(
                {
                    "type": "library",
                    "hash": "library",
                    "timestamp": entry.timestamp,
                    "help_text": "playlist",
                }
            )
            continue

        t = TrackStore.trackhashmap.get(entry.trackhash)

        if t is None:
            continue

        item = {
            "type": "track",
            "hash": entry.trackhash,
            "timestamp": entry.timestamp,
        }
        items.append(item)

    return items
