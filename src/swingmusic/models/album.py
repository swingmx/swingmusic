import dataclasses
import re
from dataclasses import dataclass

from swingmusic.models.track import Track
from swingmusic.store.plays import PlayStats, PlayStore
from swingmusic.utils.hashing import create_hash
from swingmusic.utils.auth import get_current_userid
from swingmusic.utils.parsers import get_base_title_and_versions, normalize_search_text


@dataclass(slots=True)
class Album:
    """
    Creates an album object
    """

    albumartists: list[dict[str, str]]
    albumhash: str
    artisthashes: list[str]
    base_title: str
    color: str
    blurhash: str
    created_date: int
    date: int
    duration: int
    genres: list[dict[str, str]]
    genrehashes: list[str]
    og_title: str
    title: str
    trackcount: int
    extra: dict
    pathhash: str = ""

    id: int = -1
    type: str = "album"
    image: str = ""
    _score: float = 0
    _search_title: str = ""
    _search_texts: list[str] = dataclasses.field(default_factory=list)
    versions: list[str] = dataclasses.field(default_factory=list)
    fav_userids: list[int] = dataclasses.field(default_factory=list)
    weakhash: str = ""
    is_classical: bool = False

    @property
    def plays(self) -> PlayStats:
        """
        The current user's play stats for this album.
        """
        return PlayStore.get(get_current_userid(), "album", self.albumhash)

    @property
    def playcount(self) -> int:
        return self.plays.playcount

    @property
    def playduration(self) -> int:
        return self.plays.playduration

    @property
    def lastplayed(self) -> int:
        return self.plays.lastplayed

    @property
    def is_favorite(self):
        return get_current_userid() in self.fav_userids

    def toggle_favorite_user(self, userid: int):
        """
        Adds or removes the given user from the list of users
        who have favorited the album.
        """
        if userid in self.fav_userids:
            self.fav_userids.remove(userid)
        else:
            self.fav_userids.append(userid)

    def __post_init__(self):
        self.image = self.albumhash + ".webp" + "?pathhash=" + self.pathhash
        self.populate_versions()
        self.weakhash = create_hash(
            self.og_title, ",".join(a["name"] for a in self.albumartists)
        )
        self._search_title = normalize_search_text(self.title)
        self._search_texts = [
            normalize_search_text(a["name"] + " " + self.title)
            for a in self.albumartists
        ]

        if self.og_title != self.title:
            self._search_texts.append(normalize_search_text(self.og_title))

    def populate_versions(self):
        _, self.versions = get_base_title_and_versions(self.og_title, get_versions=True)

        if "super_deluxe" in self.versions:
            self.versions.remove("deluxe")

        self.versions = [v.replace("_", " ") for v in self.versions]

    def check_type(self, tracks: list[Track], singleTrackAsSingle: bool):
        """
        Runs all the checks to determine the type of album.
        """
        tagged = self.tagged_type(tracks)
        if tagged:
            self.type = tagged
            return

        size = self.size_type(tracks)

        if self.is_single(tracks, singleTrackAsSingle) or size == "single":
            self.type = "single"
            return

        if self.is_soundtrack():
            self.type = "soundtrack"
            return

        if self.is_live_album():
            self.type = "live album"
            return

        if self.is_compilation():
            self.type = "compilation"
            return

        if self.is_ep() or size == "ep":
            self.type = "ep"
            return

        self.type = "album"

    @staticmethod
    def tagged_type(tracks: list[Track]) -> str | None:
        """
        The album type from the MusicBrainz release type tag of the first tagged track.
        """
        types = {
            "single": "single",
            "soundtrack": "soundtrack",
            "live": "live album",
            "compilation": "compilation",
            "ep": "ep",
            "album": "album",
        }

        for track in tracks:
            # INFO: The tag is named differently in Vorbis, ID3/MP4 and WMA files
            keys = ("releasetype", "musicbrainz album type", "musicbrainz/album type")
            values = next((track.extra[k] for k in keys if track.extra.get(k)), None)
            if not values:
                continue

            if isinstance(values, str):
                values = [values]

            # INFO: ID3 joins the primary and secondary types into one value
            tagged = {t.strip().lower() for value in values for t in re.split(r"[\x00/;,]", value)}
            return next((types[t] for t in types if t in tagged), None)

        return None

    @staticmethod
    def size_type(tracks: list[Track]) -> str | None:
        """
        Single or EP: under 30 minutes with 1-3 tracks
        (an EP if one runs 10+ minutes) or 4-6 tracks (EP).
        """
        totals: dict[int, int] = {}
        for t in tracks:
            tagged = int(t.extra.get("track_total", 0) or 0)
            totals[t.disc] = max(totals.get(t.disc, 0), tagged)

        if not any(totals.values()):
            return None

        total = max(sum(totals.values()), len(tracks), max(t.track for t in tracks))
        complete = len(tracks) == total

        if total > 6 or (complete and sum(t.duration for t in tracks) >= 30 * 60):
            return None

        if total > 3 or (complete and max(t.duration for t in tracks) >= 10 * 60):
            return "ep"

        return "single"

    def is_soundtrack(self) -> bool:
        """
        Checks if the album is a soundtrack.
        """
        title = self.og_title.lower()

        keywords = ["motion picture", "soundtrack"]
        for keyword in keywords:
            if keyword in title:
                return True

        # if og_title ends with "the album"
        if len(title) > 10 and title.endswith("the album"):
            return True

        return False

    def is_compilation(self) -> bool:
        """
        Checks if the album is a compilation.
        """
        artists = [a["name"] for a in self.albumartists]
        artists = "".join(artists).lower()

        if "various artists" in artists:
            return True

        substrings = {
            "the essential",
            "best of",
            "greatest hits",
            "#1 hits",
            "number ones",
            "super hits",
            "collection",
            "anthology",
            "great hits",
            "biggest hits",
            "the hits",
            "the ultimate",
            "compilation",
        }

        for substring in substrings:
            if substring in self.title.lower():
                return True

        return False

    def is_live_album(self):
        """
        Checks if the album is a live album.
        """
        keywords = ["live from", "live at", "live in", "live on", "mtv unplugged"]
        for keyword in keywords:
            if keyword in self.og_title.lower():
                return True

        return False

    def is_ep(self) -> bool:
        """
        Checks if the album is an EP.
        """
        return self.title.strip().endswith(" EP")

    def is_single(self, tracks: list[Track], singleTrackAsSingle: bool):
        """
        Checks if the album is a single.
        """
        keywords = ["single version", "- single"]

        # show_albums_as_singles = get_flag(SessionVarKeys.SHOW_ALBUMS_AS_SINGLES)

        for keyword in keywords:
            if keyword in self.og_title.lower():
                return True

        # REVIEW: Reading from the config file in a for loop will be slow
        # TODO: Find a
        if singleTrackAsSingle and self.trackcount == 1:
            return True

        if (
            len(tracks) == 1
            and (
                create_hash(tracks[0].title) == create_hash(self.title)
                or create_hash(tracks[0].title) == create_hash(self.og_title)
            )  # if they have the same title
            # and tracks[0].track == 1
            # and tracks[0].disc == 1
            # TODO: Review -> Are the above commented checks necessary?
        ):
            return True
