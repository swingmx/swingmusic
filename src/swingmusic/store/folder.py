import pathlib

from sortedcontainers import SortedSet

from swingmusic.db.libdata import TrackTable
from swingmusic.store.tracks import TrackStore


class FolderStore:
    """
    The Folder store is used to hold all the indexed tracks filepaths in memory
    for fast count operations when browsing the folder page.

    Counting from the database is super slow,
    even with a small number of folders to get the count for Up to 700 ms for 10 folders.
    By using this store, we are able to reduce that to less than 10 ms.
    """

    filepaths: SortedSet = SortedSet()
    map: dict[str, str] = {}
    """
    The map above is a dictionary that maps the folder path to the track hash, which can be used to fetch the track from the track store (a dict of track hashes to track objects).
    """


    @classmethod
    def load_filepaths(cls):
        """
        Load all the filepaths from the track store into memory.

        This is needed to speed up the process of counting the number of tracks in the folder page.
        """
        cls.filepaths.clear()
        cls.map.clear()

        for group in TrackStore.trackhashmap.values():
            for track in group.tracks:
                cls.filepaths.add(track.filepath)
                cls.map[track.filepath] = track.trackhash


    @classmethod
    def get_tracks_by_filepaths(cls, filepaths: list[str]):
        """
        Generator which tries to match TrackStore with track hash
        """
        for filepath in filepaths:
            filepath = pathlib.Path(filepath).as_posix()

            if filepath in cls.map:
                trackhash = cls.map[filepath]
                trackgroup = TrackStore.trackhashmap.get(trackhash)

                if trackgroup is None:
                    continue

                for track in trackgroup.tracks:
                    if track.filepath == filepath:
                        yield track


    @classmethod
    def count_tracks_containing_paths(cls, paths: list[str]):
        """
        Count the number of tracks in each directory.
        """

        results = [
            {"path": path, "trackcount": count_filepaths_in_dir((path, cls.filepaths))}
            for path in paths
        ]

        return results
    
    @classmethod
    def reset(cls):
        """
        Resets the folder store.
        """
        cls.filepaths.clear()
        cls.map.clear()


def dir_prefix(dirpath: str, flavour: type[pathlib.PurePath] = pathlib.PurePath) -> str:
    """
    Returns the directory as the prefix shared by the stored paths of the files
    inside it: forward slashes, ending with one. `flavour` is the path type of
    the running OS.

    The trailing slash keeps "/music/Rock" from matching "/music/Rock Classics".
    """
    prefix = flavour(dirpath).as_posix()
    return prefix if prefix.endswith("/") else prefix + "/"


def count_filepaths_in_dir(_map: tuple[str, SortedSet]):
    """
    Counts the number of filepaths that start with the given directory path.
    """
    dirpath, filepaths = _map
    prefix = dir_prefix(dirpath)

    # "0" is the character after "/": the two bisects bracket the folder's paths
    return filepaths.bisect_left(prefix[:-1] + "0") - filepaths.bisect_left(prefix)
