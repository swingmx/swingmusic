"""
Contains all the folder routes.
"""

import os
import pathlib
from pathlib import Path
from datetime import datetime

from natsort import natsorted
import psutil
from flask_openapi3 import Tag
from pydantic import BaseModel, Field
from flask_openapi3 import APIBlueprint
from showinfm import show_in_file_manager

from swingmusic import settings
from swingmusic.config import UserConfig
from swingmusic.api.auth import admin_required
from swingmusic.store.tracks import TrackStore
from swingmusic.utils.wintools import is_windows
from swingmusic.db.userdata import FavoritesTable, PlaylistTable
from swingmusic.lib.folderslib import get_files_and_dirs, get_folders
from swingmusic.lib.m3u import sort_folder_tracks
from swingmusic.serializers.track import serialize_track, serialize_tracks
from swingmusic.utils.paths import dirs_toward_root_dirs, is_path_within_root_dirs

tag = Tag(name="Folders", description="Get folders and tracks in a directory")
api = APIBlueprint("folder", __name__, url_prefix="/folder", abp_tags=[tag])


class FolderTree(BaseModel):
    folder: str = Field("$home", description="The folder to things from")
    sorttracksby: str = Field(
        "default",
        description="""The field to sort tracks by. Options: [
            "default",
            "album",
            "albumartists",
            "artists",
            "bitrate",
            "date",
            "disc",
            "duration",
            "last_mod",
            "lastplayed",
            "playduration",
            "playcount",
            "title",
            "filepath"
        ]""",
    )
    tracksort_reverse: bool = Field(
        False,
        description="Whether to reverse the sort order of the tracks",
    )
    sortfoldersby: str = Field(
        "lastmod",
        description="""The field to sort folders by.
        Options: [
            "default",
            "name",
            "lastmod",
            "trackcount",
        ]
        """,
    )
    foldersort_reverse: bool = Field(
        False,
        description="Whether to reverse the sort order of the folders",
    )
    start: int = Field(0, description="The start index")
    limit: int = Field(50, description="The max number of items to return")
    tracks_only: bool = Field(False, description="Whether to only get tracks")


@api.post("")
def get_folder_tree(body: FolderTree):
    """
    Get folder

    Returns a list of all the folders and tracks in the given folder, and the
    server's home directory.
    """
    res = _folder_tree(body)
    data = res[0] if isinstance(res, tuple) else res
    data["home"] = settings.Paths().USER_HOME_DIR.as_posix()
    return res


def _folder_tree(body: FolderTree):
    og_req_dir = body.folder
    req_dir = body.folder
    tracks_only = body.tracks_only

    config = UserConfig()
    root_dirs = config.rootDirs

    if req_dir == "$home" and "$home" in root_dirs:
        req_dir = settings.Paths().USER_HOME_DIR.as_posix()

    if req_dir == "$home":
        folders = get_folders(root_dirs)

        # if $home is a single directory, return its contents
        if len(folders) > 1:
            return {
                "folders": folders,
                "tracks": [],
            }

        if not len(folders):
            return {
                "msg": "No home directory found",
                "folders": [],
                "tracks": [],
            }, 404

        req_dir = folders[0].path

    if req_dir.startswith("$playlist"):
        splits = req_dir.split("/")

        if len(splits) == 2:
            pid = splits[1].strip()
            playlist = None

            try:
                playlist = PlaylistTable.get_by_id(int(pid))
            except ValueError:
                # find playlist by name
                playlist = PlaylistTable.get_by_name(pid)
                if playlist is None:
                    return {
                        "msg": "Playlist not found",
                        "folders": [],
                        "tracks": [],
                    }, 404

            tracks = TrackStore.get_tracks_by_trackhashes(
                playlist.trackhashes[
                    body.start : body.start + body.limit if body.limit > 0 else None
                ]
            )

            return {
                "path": f"$playlist/{playlist.name}",
                "folders": [],
                "tracks": serialize_tracks(tracks),
            }

        playlists = PlaylistTable.get_all()
        playlists = sorted(
            playlists,
            key=lambda p: datetime.strptime(p.last_updated, "%Y-%m-%d %H:%M:%S"),
            reverse=True,
        )

        return {
            "path": req_dir,
            "folders": [
                {
                    "name": p.name,
                    "path": f"$playlist/{p.id}",
                    "trackcount": p.count,
                }
                for p in playlists
            ],
            "tracks": [],
        }

    if req_dir == "$favorites":
        tracks, total = FavoritesTable.get_fav_tracks(body.start, body.limit)
        tracks = TrackStore.get_tracks_by_trackhashes([t.hash for t in tracks])

        return {
            "tracks": serialize_tracks(tracks),
            "folders": [],
            "path": req_dir,
        }

    # Resolve path to prevent directory traversal attacks
    resolved_path = pathlib.Path(req_dir).resolve()

    # Validate path is within configured root directories
    if not is_path_within_root_dirs(str(resolved_path)):
        # a folder above root directories lists only the way down to them
        below = dirs_toward_root_dirs(str(resolved_path))
        if below:
            return {
                "path": resolved_path.as_posix(),
                "folders": natsorted(get_folders(below), key=lambda f: f.name.lower()),
                "tracks": [],
                "total": 0,
            }

        return {
            "folders": [],
            "tracks": [],
            "error": "Path not within allowed directories",
        }, 403

    if not resolved_path.exists() or not resolved_path.is_dir():
        return {
            "folders": [],
            "tracks": [],
            "error": "Invalid directory",
        }, 400

    results = get_files_and_dirs(
        resolved_path,
        start=body.start,
        limit=body.limit,
        tracks_only=tracks_only,
        tracksortby=body.sorttracksby,
        foldersortby=body.sortfoldersby,
        tracksort_reverse=body.tracksort_reverse,
        foldersort_reverse=body.foldersort_reverse,
    )

    if og_req_dir == "$home" and config.showPlaylistsInFolderView:
        # Get all playlists and return them as a list of folders
        playlists_item = {
            "name": "Playlists",
            "path": "$playlists",
            "trackcount": sum(p.count for p in PlaylistTable.get_all()),
        }

        favorites_item = {
            "name": "Favorites",
            "path": "$favorites",
            "trackcount": FavoritesTable.get_fav_tracks(0, -1)[1],
        }

        results["folders"].insert(0, playlists_item)
        results["folders"].insert(0, favorites_item)

    return results


def get_all_drives(is_win: bool = False):
    """
    Returns a list of all the drives on a Windows machine.
    """
    drives_ = psutil.disk_partitions(all=True)
    drives = [Path(d.mountpoint).as_posix() for d in drives_]

    if is_win:
        return drives
    else:
        remove = (
            "/boot",
            "/tmp",
            "/snap",
            "/var",
            "/sys",
            "/proc",
            "/etc",
            "/run",
            "/dev",
        )
        drives = [d for d in drives if not d.startswith(remove)]

    return drives


class DirBrowserBody(BaseModel):
    folder: str = Field(
        "$home",
        description="The folder to list directories from",
    )


@api.post("/dir-browser")
@admin_required()
def list_folders(body: DirBrowserBody):
    """
    List folders

    Returns a list of all the folders in the given folder.
    Used when selecting root dirs. Admin only.
    """
    req_dir = body.folder.strip()
    is_win = is_windows()

    if req_dir == "":
        req_dir = "$home"

    if req_dir == "$root":
        return {
            "folders": [{"name": d, "path": d} for d in get_all_drives(is_win=is_win)]
        }

    # Resolve path to prevent directory traversal attacks
    if req_dir == "$home":
        req_dir = settings.Paths().USER_HOME_DIR.as_posix()

    req_dir = pathlib.Path(req_dir).resolve()

    if not req_dir.exists() or not req_dir.is_dir():
        return {"folders": [], "error": "Invalid directory"}, 400

    try:
        entries = os.scandir(req_dir)
    except PermissionError:
        return {"folders": []}

    # only get dirs and remove hidden dirs
    dirs: list[dict[str, str]] = []
    for entry in entries:
        entry = pathlib.Path(entry)
        name = entry.name

        if name.startswith("$"):  # ignore windows system folder
            continue

        if name.startswith("."):  # ignore unix hidden folder
            continue

        if entry.is_dir():  # lastly, check if is dir
            dirs.append({"name": name, "path": entry.resolve().as_posix()})

    dirs = natsorted(dirs, key=lambda i: i["name"])

    # prepend the parent as ".."
    dirs.insert(0, {"name": "↑", "path": req_dir.parent.as_posix()})
    # add current dir as . at index 1
    dirs.insert(1, {"name": ". (this folder)", "path": req_dir.as_posix()})

    return {
        "folders": dirs,
    }


class FolderOpenInFileManagerQuery(BaseModel):
    path: str = Field(
        description="The path to open in the file manager",
    )


@api.get("/show-in-files")
def open_in_file_manager(query: FolderOpenInFileManagerQuery):
    """
    Open in file manager

    Opens the given path in the file manager on the host machine.
    Path must be within configured root directories.
    """
    if os.environ.get("SWINGMUSIC_IN_DOCKER") == "1":
        return {"success": False, "error": "Not available in Docker"}, 400

    # Resolve path to prevent directory traversal
    resolved_path = Path(query.path).resolve()

    # Validate path is within root directories
    if not is_path_within_root_dirs(query.path):
        return {"success": False, "error": "Path not within allowed directories"}, 403

    if not resolved_path.exists():
        return {"success": False, "error": "Path does not exist"}, 404

    show_in_file_manager(str(resolved_path))

    return {"success": True}


class GetTracksInPathQuery(BaseModel):
    path: str = Field(
        description="The path to get tracks from",
    )
    tracksortby: str = Field(
        "default",
        description="The field to sort tracks by. The default sort follows the folder's m3u playlist if it has one.",
    )
    tracksort_reverse: bool = Field(
        False,
        description="Whether to reverse the sort order of the tracks",
    )


@api.get("/tracks/all")
def get_tracks_in_path(query: GetTracksInPathQuery):
    """
    Get tracks in path

    Gets all (or a max of 300) tracks from the given path and its subdirectories.

    Used when adding tracks to the queue.
    """
    # Resolve path to prevent directory traversal
    resolved_path = Path(query.path).resolve()

    # Validate path is within root directories
    if not is_path_within_root_dirs(str(resolved_path)):
        return {"tracks": [], "error": "Path not within allowed directories"}, 403

    tracks = TrackStore.get_tracks_in_path(resolved_path.as_posix())
    tracks = sort_folder_tracks(tracks, resolved_path, query.tracksortby, query.tracksort_reverse)
    tracks = (serialize_track(t) for t in tracks if Path(t.filepath).exists())

    return {
        "tracks": list(tracks)[:300],
    }
