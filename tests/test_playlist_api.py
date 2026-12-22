from types import SimpleNamespace

import pytest

from swingmusic.api import playlist as playlist_api
from swingmusic.models.playlist import Playlist
from swingmusic.store.albums import AlbumStore
from swingmusic.store.tracks import TrackGroup, TrackStore


def _make_track(trackhash: str, albumhash: str, duration: int):
    return SimpleNamespace(
        trackhash=trackhash,
        albumhash=albumhash,
        duration=duration,
        bitrate=320,
        filepath=f"/music/{trackhash}.mp3",
        title=f"Track {trackhash}",
        album=f"Album {albumhash}",
        artists=[],
        albumartists=[],
        artisthashes=[],
        date=2024,
        disc=1,
        track=1,
        folder="/music",
        image=f"{albumhash}.webp",
        is_favorite=False,
    )


def _make_album_entry(albumhash: str):
    return SimpleNamespace(
        album=SimpleNamespace(
            albumhash=albumhash,
            image=f"{albumhash}.webp",
            color="#112233",
        )
    )


@pytest.fixture
def populated_stores(monkeypatch):
    tracks = [
        _make_track("t1", "a1", 100),
        _make_track("t2", "a2", 200),
        _make_track("t3", "a3", 300),
        _make_track("t4", "a4", 400),
        _make_track("t5", "a5", 500),
    ]
    monkeypatch.setattr(
        TrackStore,
        "trackhashmap",
        {t.trackhash: TrackGroup([t]) for t in tracks},
    )
    monkeypatch.setattr(
        AlbumStore,
        "albummap",
        {f"a{i}": _make_album_entry(f"a{i}") for i in range(1, 6)},
    )
    monkeypatch.setattr(playlist_api, "serialize_tracks", lambda items: [t.trackhash for t in items])

    pl = Playlist(
        id=1,
        image=None,
        last_updated="2026-01-01 00:00:00",
        name="Road Trip",
        settings={"has_gif": False, "banner_pos": 50, "square_img": False, "pinned": False},
        trackhashes=["t1", "t2", "t3", "t4", "t5", "missing_hash"],
    )
    monkeypatch.setattr(
        playlist_api.PlaylistTable,
        "get_by_id",
        classmethod(lambda cls, pid, userid=None: pl if pid == 1 else None),
    )
    return pl


def test_get_playlist_paginated_returns_total_duration_and_first_4_images(populated_stores):
    res = playlist_api.get_playlist(
        playlist_api.PlaylistIDPath(playlistid="1"),
        playlist_api.GetPlaylistQuery(start=0, limit=2, no_tracks=False),
    )

    assert res["tracks"] == ["t1", "t2"]
    assert res["info"].count == 5
    # Total duration of all 5 present tracks (100+200+300+400+500), not just the 2-track page (300)
    assert res["info"].duration == 1500
    assert [img["image"] for img in res["info"].images] == [
        "a1.webp",
        "a2.webp",
        "a3.webp",
        "a4.webp",
    ]


def test_get_playlist_second_page_preserves_total_duration_and_cover_images(populated_stores):
    res = playlist_api.get_playlist(
        playlist_api.PlaylistIDPath(playlistid="1"),
        playlist_api.GetPlaylistQuery(start=3, limit=2, no_tracks=False),
    )

    assert res["tracks"] == ["t4", "t5"]
    assert res["info"].count == 5
    assert res["info"].duration == 1500
    assert [img["image"] for img in res["info"].images] == [
        "a1.webp",
        "a2.webp",
        "a3.webp",
        "a4.webp",
    ]


def test_get_playlist_non_numeric_id_returns_404(populated_stores):
    body, status = playlist_api.get_playlist(
        playlist_api.PlaylistIDPath(playlistid="not-a-number"),
        playlist_api.GetPlaylistQuery(start=0, limit=50, no_tracks=False),
    )

    assert status == 404
    assert body == {"msg": "Playlist not found"}


def test_get_playlist_unicode_superscript_digit_id_returns_404(populated_stores):
    body, status = playlist_api.get_playlist(
        playlist_api.PlaylistIDPath(playlistid="²"),
        playlist_api.GetPlaylistQuery(start=0, limit=50, no_tracks=False),
    )

    assert status == 404
    assert body == {"msg": "Playlist not found"}
