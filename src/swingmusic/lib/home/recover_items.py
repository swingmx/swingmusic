from swingmusic.db.userdata import CollectionTable, FavoritesTable, PlaylistTable
from swingmusic.lib.home import find_mix
from swingmusic.lib.home.recentlyadded import get_recently_added_playlist
from swingmusic.lib.home.recentlyplayed import get_recently_played_playlist
from swingmusic.lib.pagelib import collection_card
from swingmusic.lib.playlistlib import get_first_4_images
from swingmusic.serializers.album import album_serializer
from swingmusic.serializers.artist import serialize_for_card
from swingmusic.serializers.playlist import serialize_for_card as serialize_playlist
from swingmusic.serializers.track import serialize_track
from swingmusic.store.albums import AlbumStore
from swingmusic.store.artists import ArtistStore
from swingmusic.store.folder import FolderStore
from swingmusic.store.tracks import TrackStore
from swingmusic.utils.dates import timestamp_to_time_passed


def _classical_card(name: str, *args):
    """
    A work or person card from the classical home module, or None when
    classical support is off or the item is gone.
    """
    from swingmusic.lib.home.create_items import _classical_home

    home = _classical_home()
    try:
        return getattr(home, name)(*args) if home else None
    except Exception:  # noqa: BLE001
        return None


def recover_items(items: list[dict]):
    custom_playlists = [
        {"name": "recentlyadded", "handler": get_recently_added_playlist},
        {"name": "recentlyplayed", "handler": get_recently_played_playlist},
    ]
    recovered = []

    for item in items:
        if not isinstance(item, dict):
            # Skip None / malformed entries (e.g. already-persisted bad data)
            # so a single bad item can't crash the whole homepage.
            continue

        recovered_item = None

        if item["type"] == "album":
            album = AlbumStore.get_album_by_hash(item["hash"])
            if album is None:
                continue

            album = album_serializer(
                album,
                to_remove={
                    "genres",
                    "count",
                    "duration",
                    "albumartists_hashes",
                    "og_title",
                },
            )

            recovered_item = {
                "type": "album",
                "item": album,
            }
        elif item["type"] == "artist":
            artist = ArtistStore.get_artist_by_hash(item["hash"])
            if artist is not None:
                recovered_item = {
                    "type": "artist",
                    "item": serialize_for_card(artist),
                }
            else:
                card = _classical_card("person_card", item["hash"])
                if card is None:
                    continue
                recovered_item = {"type": "artist", "item": card}
        elif item["type"] == "work":
            card = _classical_card("work_card", item["hash"], item.get("albumhash"))
            if card is None:
                continue
            recovered_item = {"type": "work", "item": card}
        elif item["type"] == "folder":
            count = FolderStore.count_tracks_containing_paths([item["hash"]])

            recovered_item = {
                "type": "folder",
                "item": {
                    "path": item["hash"],
                    "count": count[0]["trackcount"],
                },
            }
        elif item["type"] == "playlist":
            if item.get("is_custom"):
                playlist, _ = next(
                    i["handler"]()
                    for i in custom_playlists
                    if i["name"] == item["hash"]
                )
                playlist.images = [i["image"] for i in playlist.images]

                playlist = serialize_playlist(
                    playlist, to_remove={"settings", "duration"}
                )
                recovered_item = {
                    "type": "playlist",
                    "item": playlist,
                }
            else:
                playlist = PlaylistTable.get_by_id(item["hash"])
                if playlist is None:
                    continue

                tracks = TrackStore.get_tracks_by_trackhashes(playlist.trackhashes)
                playlist.clear_lists()

                if not playlist.has_image:
                    images = get_first_4_images(tracks)
                    images = [i["image"] for i in images]
                    playlist.images = images

                recovered_item = {
                    "type": "playlist",
                    "item": serialize_playlist(playlist),
                }
        elif item["type"] == "collection":
            collection = CollectionTable.get_by_id(int(item["hash"]))
            if collection is None:
                continue

            recovered_item = {
                "type": "collection",
                "item": collection_card(collection),
            }
        elif item["type"] == "favorite":
            image = None
            last_trackhash = FavoritesTable.get_last_trackhash()

            if last_trackhash:
                trackhash = last_trackhash.replace("track_", "")
                entry = TrackStore.trackhashmap.get(trackhash)
                if entry:
                    image = entry.tracks[0].image

            recovered_item = {
                "type": "favorite",
                "item": {
                    "count": FavoritesTable.count_tracks(),
                    "image": image,
                },
            }
        elif item["type"] == "library":
            recovered_item = {
                "type": "library",
                "item": {"count": len(TrackStore.trackhashmap)},
            }
        elif item["type"] == "track":
            track = TrackStore.trackhashmap.get(item["hash"])
            if track is None:
                continue

            recovered_item = {
                "type": "track",
                "item": serialize_track(track.get_best()),
            }

        elif item["type"] == "mix":
            try:
                splits = item["hash"].split(".")
                mixid = splits[0]
                sourcehash = splits[1]
            except IndexError:
                continue

            mix = find_mix(mixid, sourcehash)
            if mix is None:
                continue

            recovered_item = {
                "type": "mix",
                "item": mix,
            }

        if recovered_item is not None:
            helptext = item.get("help_text") or item.get("type")
            secondary_text = item.get("secondary_text")

            if "secondary_text" in item:
                secondary_text = item["secondary_text"]
            elif "timestamp" in item:
                try:
                    secondary_text = timestamp_to_time_passed(item["timestamp"])
                except Exception:
                    secondary_text = None

            if helptext:
                recovered_item["item"]["help_text"] = helptext

            if secondary_text:
                recovered_item["item"]["time"] = secondary_text

            recovered.append(recovered_item)

    return recovered
