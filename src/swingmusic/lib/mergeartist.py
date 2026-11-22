"""
Merges one artist into another by patching the in-memory stores, then moves
the saved user data and album images in a background thread.
"""

import logging
import threading

from sqlalchemy import select, update

from swingmusic.config import UserConfig
from swingmusic.db.engine import DbEngine
from swingmusic.db.userdata import HashSnapshotTable, LibDataTable
from swingmusic.lib.albumslib import create_albums
from swingmusic.lib.artistmerges import ArtistMerges
from swingmusic.lib.collectives import Collectives
from swingmusic.lib.hashmigration import migrate_user_data
from swingmusic.lib.populate import get_image
from swingmusic.lib.tagger import create_artists
from swingmusic.models import Track
from swingmusic.settings import Paths
from swingmusic.store.albums import AlbumStore
from swingmusic.store.artists import ArtistMapEntry, ArtistStore
from swingmusic.store.folder import FolderStore
from swingmusic.store.plays import PlayStats, PlayStore
from swingmusic.store.tracks import TrackStore
from swingmusic.utils.threading import background

log = logging.getLogger(__name__)

LOCK = threading.Lock()

# a retagged track with the track and album hashes it had before
Moved = tuple[Track, str, str]


def union(*lists: list[int]) -> list[int]:
    return list(dict.fromkeys(i for items in lists for i in items))


def move_tracks(source: ArtistMapEntry) -> list[Moved]:
    """
    Applies the merge rules to the source artist's tracks and moves them to their new hashes.
    """
    trackhashes = set(source.trackhashes)
    for albumhash in source.albumhashes:
        entry = AlbumStore.albummap.get(albumhash)
        if entry is not None:
            trackhashes |= entry.trackhashes

    merge_albums = UserConfig().mergeAlbums
    moved: list[Moved] = []

    for trackhash in trackhashes:
        group = TrackStore.trackhashmap.get(trackhash)

        for track in list(group.tracks) if group else []:
            old = (track.trackhash, track.albumhash)
            if track.apply_artist_merges(merge_albums):
                TrackStore.remove_track(track)
                moved.append((track, *old))

    for track, _, _ in moved:
        track.recreate_trackhash()
        track.set_search_texts()
        TrackStore.add_track(track)

    for track, _, _ in moved:
        FolderStore.map[track.filepath] = track.trackhash
        group = TrackStore.trackhashmap[track.trackhash]
        users = union(*(t.fav_userids for t in group.tracks))

        for member in group.tracks:
            member.fav_userids = list(users)

    return moved


def rebuild_albums(moved: list[Moved]):
    """
    Recreates the albums the moved tracks left and joined, keeping their colors and favorites.
    """
    origins: dict[str, set[str]] = {}
    for track, _, old in moved:
        origins.setdefault(old, {old})
        origins.setdefault(track.albumhash, {track.albumhash}).add(old)

    previous = {h: AlbumStore.albummap.pop(h, None) for h in origins}
    trackhashes = {track.trackhash for track, _, _ in moved}

    for entry in previous.values():
        if entry is not None:
            trackhashes |= entry.trackhashes & TrackStore.trackhashmap.keys()

    for album, hashes in create_albums(trackhashes):
        if album.albumhash not in origins:
            continue

        # the album's own previous entry first, so its color wins
        olds = sorted(origins[album.albumhash], key=lambda h: h != album.albumhash)

        for entry in filter(None, (previous[h] for h in olds)):
            if not album.color:
                album.color, album.blurhash = entry.album.color, entry.album.blurhash

            album.fav_userids = union(album.fav_userids, entry.album.fav_userids)
            album.is_classical = album.is_classical or entry.album.is_classical

        AlbumStore.index_new_album(album, hashes)


def rebuild_artists(
    source: str, target: str, moved: list[Moved], tracks: dict[str, str], albums: dict[str, str]
):
    """
    Folds the source artist's entry into the target's and re-keys the hashes
    held by the other artists on the moved tracks.
    """
    src = ArtistStore.artistmap.pop(source)
    dst = ArtistStore.artistmap[target]

    trackhashes = {tracks.get(h, h) for h in src.trackhashes | dst.trackhashes}
    albumhashes = {albums.get(h, h) for h in src.albumhashes | dst.albumhashes}

    known = TrackStore.get_tracks_by_trackhashes(trackhashes)

    for artist, itstracks, italbums in create_artists([target], known):
        if artist.artisthash != target:
            continue

        # albums the artist only appears on as an album artist are not found from its tracks
        italbums |= albumhashes & AlbumStore.albummap.keys()
        itstracks |= trackhashes & TrackStore.trackhashmap.keys()
        artist.albumcount, artist.trackcount = len(italbums), len(itstracks)

        artist.image = dst.artist.image
        artist.color, artist.blurhash = dst.artist.color, dst.artist.blurhash
        artist.fav_userids = union(dst.artist.fav_userids, src.artist.fav_userids)

        ArtistStore.artistmap[target] = ArtistMapEntry(
            artist=artist, albumhashes=italbums, trackhashes=itstracks
        )

    others = {
        a["artisthash"] for track, _, _ in moved for a in (*track.artists, *track.albumartists)
    } - {source, target}

    for entry in filter(None, map(ArtistStore.artistmap.get, others)):
        entry.trackhashes = {tracks.get(h, h) for h in entry.trackhashes}
        entry.albumhashes = {albums.get(h, h) for h in entry.albumhashes}


def move_play_stats(source: str, target: str, tracks: dict[str, str], albums: dict[str, str]):
    """
    Moves every user's play stats to the new hashes. The target artist's stats
    are summed from its tracks, so a track that credited both artists counts once.
    """
    trackhashes = ArtistStore.artistmap[target].trackhashes

    for user in PlayStore.stats.values():
        for itemtype, mapping in (("track", tracks), ("album", albums)):
            stats = user.get(itemtype, {})

            for old, new in mapping.items():
                plays = stats.pop(old, None)
                if plays is not None:
                    stats.setdefault(new, PlayStats()).add(
                        plays.playduration, plays.lastplayed, plays.playcount
                    )

        total = PlayStats()
        for plays in filter(None, map(user.get("track", {}).get, trackhashes)):
            total.add(plays.playduration, plays.lastplayed, plays.playcount)

        user.get("artist", {}).pop(source, None)
        if total.playcount:
            user.setdefault("artist", {})[target] = total


def move_album_images(albums: dict[str, str]):
    """
    Renames the thumbnails and colors of re-hashed albums, extracting a thumbnail
    only when there is none to rename.
    """
    paths = Paths()
    folders = [
        paths.og_thumb_path,
        paths.lg_thumb_path,
        paths.md_thumb_path,
        paths.sm_thumb_path,
        paths.xsm_thumb_path,
    ]

    for old, new in albums.items():
        for folder in folders:
            image, renamed = folder / f"{old}.webp", folder / f"{new}.webp"
            if image.exists() and not renamed.exists():
                image.rename(renamed)

        if not (paths.og_thumb_path / f"{new}.webp").exists():
            get_image(AlbumStore.get_album_tracks(new), paths=paths)

    with DbEngine.manager(commit=True) as session:
        for old, new in albums.items():
            exists = session.scalar(
                select(LibDataTable.id).where(LibDataTable.itemhash == "album" + new)
            )

            if exists is None:
                session.execute(
                    update(LibDataTable)
                    .where(LibDataTable.itemhash == "album" + old)
                    .values(itemhash="album" + new)
                )


def finish_merge(
    source: str,
    target: str,
    tracks: dict[str, str],
    albums: dict[str, str],
    files: dict[str, tuple[str, str]],
):
    """
    Moves the saved user data and album images of a merge to the new hashes.
    """
    try:
        migrate_user_data(tracks, albums, {source: target})
        HashSnapshotTable.apply(files, [])
        move_album_images(albums)
    except Exception:
        # the rule is saved, so the next library load moves whatever is left
        log.exception("Could not finish merging artist %s into %s", source, target)


def merge_artist(source: str, target: str) -> bool:
    """
    Merges the source artist into the target, for good. Returns False if either is unknown.
    """
    with LOCK:
        src = ArtistStore.artistmap.get(source)
        dst = ArtistStore.artistmap.get(target)

        if src is None or dst is None or source == target:
            return False

        ArtistMerges.add(source, dst.artist.name)
        moved = move_tracks(src)

        if moved:
            rebuild_albums(moved)

        tracks = {
            old: track.trackhash
            for track, old, _ in moved
            if old != track.trackhash and old not in TrackStore.trackhashmap
        }
        albums = {
            old: track.albumhash
            for track, _, old in moved
            if old != track.albumhash and old not in AlbumStore.albummap
        }

        rebuild_artists(source, target, moved, tracks, albums)
        move_play_stats(source, target, tracks, albums)
        Collectives.replace_member(source, target)
        files = {track.filepath: (track.trackhash, track.albumhash) for track, _, _ in moved}

    background(finish_merge)(source, target, tracks, albums, files)
    return True
