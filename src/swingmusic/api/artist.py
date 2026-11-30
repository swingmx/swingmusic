"""
Contains all the artist(s) routes.
"""

import io
import logging
import math
import random
from datetime import datetime, timezone
from time import perf_counter
from typing import Any

from flask import request
from flask_openapi3 import APIBlueprint, Tag
from PIL import Image
from pydantic import BaseModel, Field, ValidationError
from swingmusic.api.apischemas import (
    AlbumLimitSchema,
    ArtistHashSchema,
    ArtistLimitSchema,
    TrackLimitSchema,
)

from swingmusic.api.auth import admin_required
from swingmusic.config import UserConfig
from swingmusic.db.userdata import SimilarArtistTable
from swingmusic.lib import artistimages
from swingmusic.lib.collectives import Collectives
from swingmusic.lib.displaynames import DisplayNames
from swingmusic.lib.mergeartist import merge_artist
from swingmusic.lib.pagelib import refresh_collection_images
from swingmusic.lib.sortlib import sort_tracks

from swingmusic.serializers.album import serialize_for_card_many
from swingmusic.serializers.artist import serialize_for_cards, serialize_for_card
from swingmusic.serializers.track import serialize_track

from swingmusic.store.albums import AlbumStore
from swingmusic.store.artists import ArtistStore
from swingmusic.store.plays import PlayStore
from swingmusic.store.tracks import TrackStore
from swingmusic.utils.auth import get_current_userid
from swingmusic.utils.threading import background
from swingmusic.utils.stats import listening_rank, listening_summary

log = logging.getLogger(__name__)

bp_tag = Tag(name="Artist", description="Single artist")
api = APIBlueprint("artist", __name__, url_prefix="/artist", abp_tags=[bp_tag])


class GetArtistAlbumsQuery(AlbumLimitSchema):
    all: bool = Field(
        description="Whether to ignore albumlimit and return all albums", default=False
    )


class ClassicalFilterQuery(BaseModel):
    category: str = Field("", description="Composer pages: only works in this category slug")
    composer: str = Field("", description="Performer pages: only works by this composer hash")


class GetArtistQuery(TrackLimitSchema, GetArtistAlbumsQuery, ClassicalFilterQuery):
    albumlimit: int = Field(7, description="The number of albums to return")


def _classical_kind(artisthash: str) -> str | None:
    """
    "composer" or "performer" when the hash is a classical person and
    classical support is on, else None.
    """
    try:
        from swingmusic.premium import classical_available

        if not classical_available():
            return None
        from swingmusic.premium.classical.serializers import person_kind

        return person_kind(artisthash)
    except Exception:  # noqa: BLE001
        return None


def _classical_filter(kind: str, query: ClassicalFilterQuery) -> str | None:
    return (query.category if kind == "composer" else query.composer) or None


# sections of a classical person's albums, in page order
CLASSICAL_SECTIONS = ("classical", "albums", "singles_and_eps", "live", "soundtracks", "compilations", "appearances")


def _classical_album_sections(page: dict, artisthash: str, limit: int | None) -> dict[str, list]:
    """
    The person's classical albums, then their other library albums by type,
    each album listed once.
    """
    seen = set(page["albumhashes"])
    groups = _album_groups(artisthash, split_types=True) or {}
    sections: dict[str, list] = {"classical": page["albums"]}
    for key in CLASSICAL_SECTIONS[1:]:
        sections[key] = serialize_for_card_many([a for a in groups.get(key, []) if a.albumhash not in seen])
    return {key: value[:limit] if limit else value for key, value in sections.items()}


@api.get("/<string:artisthash>")
def get_artist(path: ArtistHashSchema, query: GetArtistQuery):
    """
    Get artist

    Returns artist data, tracks and genres for the given artisthash.
    """
    artisthash = path.artisthash
    limit = query.limit

    kind = _classical_kind(artisthash)
    if kind is not None:
        from swingmusic.premium.classical.serializers import serialize_person

        page = serialize_person(artisthash, _classical_filter(kind, query))
        page["albums"] = _classical_album_sections(page, artisthash, query.albumlimit)
        del page["albumhashes"]
        page["listening"] = _person_listening(artisthash)
        return page

    entry = ArtistStore.artistmap.get(artisthash)

    if entry is None:
        return {"error": "Artist not found"}, 404

    tracks = TrackStore.get_tracks_by_trackhashes(entry.trackhashes)
    tracks = sort_tracks(tracks, key="playcount", reverse=True)
    tcount = len(tracks)

    artist = entry.artist
    if artist.albumcount == 0 and tcount < 10:
        limit = tcount

    try:
        year = datetime.fromtimestamp(artist.date, tz=timezone.utc).year
    except ValueError:
        year = 0

    genres = [*artist.genres]
    decade = None

    if year:
        decade = math.floor(year / 10) * 10
        decade = str(decade)[2:] + "s"

    if decade:
        genres.insert(0, {"name": decade, "genrehash": decade})

    listening = listening_summary(tracks)
    if listening is not None:
        durations = PlayStore.durations(get_current_userid(), "artist")
        rank = listening_rank(artisthash, durations)
        listening["rank"] = {**rank, "of": "artists"} if rank else None
    duration = sum(t.duration for t in tracks) if tracks else 0
    tracks = tracks[:limit] if (limit and limit != -1) else tracks
    tracks = [
        {
            **serialize_track(t),
            "help_text": (
                "unplayed"
                if t.playcount == 0
                else f"{t.playcount} play{'' if t.playcount == 1 else 's'}"
            ),
        }
        for t in tracks
    ]

    query.limit = query.albumlimit
    albums = get_artist_albums(path, query)

    return {
        "type": "artist",
        "artist": {
            **serialize_for_card(artist),
            "duration": duration,
            "trackcount": tcount,
            "albumcount": artist.albumcount,
            "genres": genres,
            "is_favorite": artist.is_favorite,
            "display_name": DisplayNames.get(artisthash),
            **_members(artisthash),
        },
        "tracks": tracks,
        "albums": albums,
        "listening": listening,
    }


def _members(artisthash: str) -> dict:
    """
    A collective's member cards under "members"; for an artist, the cards of
    the collectives it is in under "collectives", if any.
    """
    members = Collectives.members(artisthash)
    if members is None:
        within = ArtistStore.get_artists_by_hashes(Collectives.containing(artisthash))
        return {"collectives": serialize_for_cards(within)} if within else {}

    return {"members": serialize_for_cards(ArtistStore.get_artists_by_hashes(members))}


def _person_listening(hash_: str) -> dict | None:
    """
    Listening totals for a composer or performer page, with its most
    played work in place of a top track.
    """
    from swingmusic.premium.classical.listening import person_rank, person_trackhashes, top_work

    tracks = TrackStore.get_tracks_by_trackhashes(person_trackhashes(hash_))
    listening = listening_summary(tracks)
    if listening is None:
        return None
    del listening["top_track"]
    listening["top_work"] = top_work(tracks)
    listening["rank"] = person_rank(hash_)
    return listening


@api.get("/<artisthash>/albums")
def get_artist_albums(path: ArtistHashSchema, query: GetArtistAlbumsQuery):
    """
    Get artist albums.
    """
    return_all = query.all
    artisthash = path.artisthash

    limit = query.limit

    kind = _classical_kind(artisthash)
    if kind is not None:
        from swingmusic.premium.classical.serializers import person_albums

        page = person_albums(artisthash)
        res = _classical_album_sections(page, artisthash, None if return_all else limit)
        res["artistname"] = page["name"]
        return res

    entry = ArtistStore.artistmap.get(artisthash)

    if entry is None:
        return {"error": "Artist not found"}, 404

    res = _album_groups(artisthash)
    all_albums = [a for group in res.values() for a in group]

    if return_all:
        limit = len(all_albums)

    # loop through the res dict and serialize the albums
    for key, value in res.items():
        res[key] = serialize_for_card_many(value[:limit])

    res["artistname"] = entry.artist.name
    return res


def _album_groups(artisthash: str, split_types: bool = False, check_types: bool = True) -> dict[str, list] | None:
    """
    A library artist's albums grouped as albums, singles_and_eps,
    compilations, and appearances, newest first. With `split_types`, live
    albums and soundtracks get their own groups. None for a non-artist.
    Pass `check_types=False` when every album's type is already set.
    """
    entry = ArtistStore.artistmap.get(artisthash)
    if entry is None:
        return None

    albums = AlbumStore.get_albums_by_hashes(entry.albumhashes)
    tracks = TrackStore.get_tracks_by_trackhashes(entry.trackhashes)

    missing_albumhashes = {
        t.albumhash for t in tracks if t.albumhash not in {a.albumhash for a in albums}
    }

    albums.extend(AlbumStore.get_albums_by_hashes(missing_albumhashes))
    albumdict = {a.albumhash: a for a in albums}

    if check_types:
        config = UserConfig()
        for album in albumdict.values():
            album.check_type(AlbumStore.get_album_tracks(album.albumhash), config.showAlbumsAsSingles)

    albums = [a for a in albumdict.values()]
    all_albums = sorted(albums, key=lambda a: a.date, reverse=True)

    res: dict[str, Any] = {
        "albums": [],
        "appearances": [],
        "compilations": [],
        "singles_and_eps": [],
    }
    if split_types:
        res["live"] = []
        res["soundtracks"] = []

    # a collective owns the albums of any of its members
    owners = set(Collectives.members(artisthash) or [artisthash])

    for album in all_albums:
        is_appearance = (
            album.albumhash in missing_albumhashes
            or owners.isdisjoint(album.artisthashes)
        )

        if album.type == "single" or album.type == "ep":
            res["singles_and_eps"].append(album)
        elif is_appearance:
            res["appearances"].append(album)
        elif album.type == "compilation":
            res["compilations"].append(album)
        elif split_types and album.type == "live album":
            res["live"].append(album)
        elif split_types and album.type == "soundtrack":
            res["soundtracks"].append(album)
        else:
            res["albums"].append(album)

    return res


ARTIST_PAGE_SECTIONS = ("albums", "singles_and_eps", "compilations", "appearances")


def _image_version(image: str) -> str:
    return image.partition("?")[2]


def _year(timestamp: int) -> int:
    try:
        return datetime.fromtimestamp(timestamp, tz=timezone.utc).year if timestamp else 0
    except (OverflowError, OSError, ValueError):
        return 0


def search_index() -> dict:
    """
    Every artist and album, compact, for searching on the client.

    artists: [hash, name, display name, blurhash, image query, album positions in artist page order]
    A collective's row ends with its member hashes.
    albums: [hash, title, first version, year, blurhash, album artist positions]
    Artists come most played first; classical composers outside the artist list are appended.
    """
    albums = AlbumStore.get_flat_list()
    config = UserConfig()
    for album in albums:
        album.check_type(AlbumStore.get_album_tracks(album.albumhash), config.showAlbumsAsSingles)
    position = {a.albumhash: i for i, a in enumerate(albums)}

    def order(albumhashes) -> list[int]:
        return list(dict.fromkeys(position[h] for h in albumhashes if h in position))

    def page_order(artisthash: str) -> list[int]:
        if _classical_kind(artisthash) is not None:
            from swingmusic.premium.classical.serializers import person_albums

            classical = (person_albums(artisthash, album_card=lambda _: None) or {}).get("albumhashes", [])
            groups = _album_groups(artisthash, split_types=True, check_types=False) or {}
            rest = [a.albumhash for key in CLASSICAL_SECTIONS[1:] for a in groups.get(key, [])]
            return order([*classical, *rest])

        groups = _album_groups(artisthash, check_types=False) or {}
        return order(a.albumhash for key in ARTIST_PAGE_SECTIONS for a in groups.get(key, []))

    artists = sorted(ArtistStore.get_flat_list(), key=lambda a: a.playduration, reverse=True)
    rows = [
        [
            a.artisthash,
            a.name,
            DisplayNames.get(a.artisthash) or "",
            a.blurhash,
            _image_version(a.image),
            page_order(a.artisthash),
            *([Collectives.members(a.artisthash)] if a.artisthash in Collectives.items else []),
        ]
        for a in artists
    ]

    seen = {a.artisthash for a in artists}
    for composerhash, name, image in _composers():
        if composerhash not in seen:
            rows.append([composerhash, name, "", "", _image_version(image), page_order(composerhash)])

    artist_position = {row[0]: i for i, row in enumerate(rows)}
    return {
        "artists": rows,
        "albums": [
            [
                a.albumhash,
                a.title,
                (a.versions or [""])[0],
                _year(a.date),
                a.blurhash,
                [artist_position[h] for h in a.artisthashes if h in artist_position],
            ]
            for a in albums
        ],
    }


def _composers() -> list[tuple[str, str, str]]:
    """
    (hash, name, image) for every composer with works, when classical support is on.
    """
    try:
        from swingmusic.premium import classical_available

        if not classical_available():
            return []
        from swingmusic.premium.classical.classicalstore import ClassicalStore
        from swingmusic.premium.classical.home import person_card
    except Exception:  # noqa: BLE001
        return []

    return [
        (c.composerhash, c.name, (person_card(c.composerhash) or {}).get("image", ""))
        for c in ClassicalStore.composermap.values()
        if c.workhashes
    ]


@api.get("/<artisthash>/tracks")
def get_all_artist_tracks(path: ArtistHashSchema):
    """
    Get artist tracks

    Returns all artists by a given artist. For a composer or performer,
    returns their repertoire as works with movements, for queueing.
    """
    if _classical_kind(path.artisthash) is not None:
        from swingmusic.premium.classical.serializers import serialize_person_tracks

        return serialize_person_tracks(path.artisthash)

    tracks = ArtistStore.get_artist_tracks(path.artisthash)
    tracks = sort_tracks(tracks, key="playcount", reverse=True)
    tracks = [
        {
            **serialize_track(t),
            "help_text": (
                "unplayed"
                if t.playcount == 0
                else f"{t.playcount} play{'' if t.playcount == 1 else 's'}"
            ),
        }
        for t in tracks
    ]

    return tracks


@api.get("/<artisthash>/works")
def get_artist_works(path: ArtistHashSchema, query: ClassicalFilterQuery):
    """
    Get every work by a composer, or recorded by a performer

    Filtered by `category` (composers) or `composer` (performers). Responds
    404 for anyone else.
    """
    kind = _classical_kind(path.artisthash)
    if kind is None:
        return {"error": "Not a composer or performer"}, 404

    from swingmusic.premium.classical.serializers import serialize_person_works

    return serialize_person_works(path.artisthash, _classical_filter(kind, query))


@api.get("/<artisthash>/similar")
def get_similar_artists(path: ArtistHashSchema, query: ArtistLimitSchema):
    """
    Get similar artists.
    """
    limit = query.limit
    members = Collectives.members(path.artisthash)
    results = [SimilarArtistTable.get_by_hash(h) for h in members or [path.artisthash]]
    hashes = {h for result in results if result is not None for h in result.get_artist_hash_set()}

    # a collective is not similar to its own members
    similar = ArtistStore.get_artists_by_hashes(hashes - set(members or []))

    if len(similar) > limit:
        similar = random.sample(similar, min(limit, len(similar)))

    return serialize_for_cards(similar[:limit])


class EditArtistForm(BaseModel):
    """
    Sent as multipart, with the new image as an optional `image` file.
    """

    data: str = Field("{}", description="JSON with any of: display_name, members, use_grid")


class EditArtistData(BaseModel):
    display_name: str | None = Field(None, max_length=200, description="The display name, empty to reset. Names a collective.")
    members: list[str] | None = Field(None, description="A collective's artist hashes. An empty list deletes it.")
    use_grid: bool = Field(False, description="Replace a collective's custom image with its member grid")


def _save_image(image: bytes, entry, is_collective: bool):
    try:
        artistimages.save_artist_image(io.BytesIO(image), entry)
    except (OSError, Image.DecompressionBombError):
        log.exception("Could not save the image of artist %s", entry.artist.artisthash)
        return

    if not is_collective:
        Collectives.refresh_images(entry.artist.artisthash)
        refresh_collection_images(entry.artist.artisthash)


@api.put("/<artisthash>")
@admin_required()
def edit_artist(path: ArtistHashSchema, form: EditArtistForm):
    """
    Edits an artist's display name and image, or a collective's name, image and members.

    Sending members to a hash that is not in the library creates a collective there.
    """
    try:
        data = EditArtistData.model_validate_json(form.data)
    except ValidationError:
        return {"msg": "Invalid data"}, 400

    artisthash = path.artisthash
    name = (data.display_name or "").strip()
    is_collective = artisthash in Collectives.items

    if data.members is not None:
        if not is_collective and artisthash in ArtistStore.artistmap:
            return {"msg": "Not a collective"}, 400

        if not data.members:
            Collectives.remove(artisthash)
            return {"deleted": True}

        members = [
            m for m in dict.fromkeys(data.members)
            if m in ArtistStore.artistmap and m not in Collectives.items
        ]

        if not members or not (is_collective or name):
            return {"msg": "A collective needs a name and at least one artist"}, 400

        Collectives.put(artisthash, name, members)
        is_collective = True
    elif is_collective and name:
        Collectives.put(artisthash, name)

    entry = ArtistStore.artistmap.get(artisthash)
    if entry is None:
        return {"msg": "Artist not found"}, 404

    if not is_collective and "display_name" in data.model_fields_set:
        DisplayNames.set(entry.artist.name, name or None)

    upload = request.files.get("image")

    if upload is not None:
        image = upload.stream.read(artistimages.MAX_IMAGE_BYTES + 1)
        if len(image) > artistimages.MAX_IMAGE_BYTES:
            return {"msg": "Image is larger than 15MB"}, 413

        try:
            artistimages.check_image(image)
        except (OSError, Image.DecompressionBombError):
            return {"msg": "Invalid image"}, 400

        if is_collective:
            Collectives.items[artisthash]["custom_image"] = True
            Collectives.save()

        background(_save_image)(image, entry, is_collective)
    elif is_collective:
        Collectives.refresh_image(artisthash, use_grid=data.use_grid)

    return {
        "artisthash": artisthash,
        "name": entry.artist.name,
        **({"members": Collectives.members(artisthash)} if is_collective else {}),
        "display_name": DisplayNames.get(artisthash),
        "image": entry.artist.image,
        "color": entry.artist.color,
        "blurhash": entry.artist.blurhash,
    }


class MergeArtistBody(BaseModel):
    into: str = Field(description="The hash of the artist to merge into")


@api.post("/<artisthash>/merge")
@admin_required()
def merge_into_artist(path: ArtistHashSchema, body: MergeArtistBody):
    """
    Merges the artist into another one, for good.
    """
    if path.artisthash == body.into:
        return {"msg": "Cannot merge an artist into itself"}, 400

    if path.artisthash in Collectives.items or body.into in Collectives.items:
        return {"msg": "Cannot merge a collective"}, 400

    start = perf_counter()
    if not merge_artist(path.artisthash, body.into):
        return {"msg": "Artist not found"}, 404

    log.info("Merged artist %s into %s in %.1fms", path.artisthash, body.into, (perf_counter() - start) * 1000)
    return {"artisthash": body.into}
