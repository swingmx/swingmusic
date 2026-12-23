from types import SimpleNamespace

import pytest

from swingmusic.store.tracks import TrackGroup, TrackStore


def _make_track(trackhash: str, filepath: str, bitrate: int = 320):
    return SimpleNamespace(
        trackhash=trackhash,
        filepath=filepath,
        bitrate=bitrate,
    )


@pytest.fixture
def store_with_tracks(monkeypatch):
    t1 = _make_track("h1", "/music/a.mp3")
    t2 = _make_track("h2", "/music/b.mp3")
    t3 = _make_track("h3", "/music/c.mp3")
    dup1 = _make_track("h4", "/music/dup_high.flac", bitrate=1000)
    dup2 = _make_track("h4", "/music/dup_low.mp3", bitrate=128)
    partial1 = _make_track("h5", "/music/keep.flac", bitrate=1000)
    partial2 = _make_track("h5", "/music/drop.mp3", bitrate=128)

    monkeypatch.setattr(
        TrackStore,
        "trackhashmap",
        {
            "h1": TrackGroup([t1]),
            "h2": TrackGroup([t2]),
            "h3": TrackGroup([t3]),
            "h4": TrackGroup([dup1, dup2]),
            "h5": TrackGroup([partial1, partial2]),
        },
    )


def test_remove_tracks_by_filepaths_removes_all_requested_tracks(store_with_tracks):
    TrackStore.remove_tracks_by_filepaths({"/music/a.mp3", "/music/b.mp3", "/music/c.mp3"})

    assert "h1" not in TrackStore.trackhashmap
    assert "h2" not in TrackStore.trackhashmap
    assert "h3" not in TrackStore.trackhashmap
    assert "h4" in TrackStore.trackhashmap
    assert "h5" in TrackStore.trackhashmap


def test_remove_tracks_by_filepaths_removes_all_duplicates_in_same_group(store_with_tracks):
    TrackStore.remove_tracks_by_filepaths({"/music/dup_high.flac", "/music/dup_low.mp3"})

    assert "h4" not in TrackStore.trackhashmap


def test_remove_tracks_by_filepaths_keeps_remaining_tracks_in_group(store_with_tracks):
    TrackStore.remove_tracks_by_filepaths({"/music/drop.mp3"})

    assert "h5" in TrackStore.trackhashmap
    assert [t.filepath for t in TrackStore.trackhashmap["h5"].tracks] == ["/music/keep.flac"]


def test_remove_tracks_by_filepaths_handles_empty_input(store_with_tracks):
    TrackStore.remove_tracks_by_filepaths(set())

    assert set(TrackStore.trackhashmap.keys()) == {"h1", "h2", "h3", "h4", "h5"}
