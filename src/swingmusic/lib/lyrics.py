import pathlib
import re
from pathlib import Path

from swingmusic.store.tracks import TrackStore


# # # # # # # # # # # # # # # # # # # #
# Functions for parsing lyrics lines  #
# # # # # # # # # # # # # # # # # # # #


TIME_TAG = re.compile(r"\d+:\d+(\.\d+)?")
WORD_TAG = re.compile(r"<(\d+:\d+(?:\.\d+)?)>")


def tag_to_ms(tag: str) -> float:
    minutes, seconds = tag.split(":", 1)
    return round(int(minutes) * 60_000 + float(seconds) * 1000, 3)


def tag_type(content: str) -> str | None:
    """
    Returns "time" for a tag like 01:23.45, "meta" for a known tag like ar:Artist,
    and None for any other bracketed text, such as a [Chorus] or [Verse 1: Name] heading.
    """
    if TIME_TAG.fullmatch(content):
        return "time"

    name, colon, _ = content.partition(":")
    if colon and name.lower() in Lyrics.SUPPORTED_METATAGS:
        return "meta"

    return None


def parse_lyrics_lines(lyrics: str) -> list[dict]:
    """
    Split lyrics into lines and determine there tag type.

    Parses the tag if the following format is present: [tag]*[tags] <body>
    else tag_type is unknown
    tag-type and tags are lists combined by their index


    :param lyrics: Full lyrics body
    :return: {'tag_types', 'body', 'tags'}
    """

    entries = []
    for line in lyrics.splitlines():
        data = {"tag_types": [], "tags": []}
        rest = line
        while rest.startswith("[") and "]" in rest:
            content, after = rest[1:].split("]", 1)
            kind = tag_type(content)

            if kind is None:
                break

            data["tags"].append(content)
            data["tag_types"].append(kind)
            data["body"] = rest = after

        if not data["tags"]:
            comment = line.startswith("#")
            data = {
                "tag_types": ["comment" if comment else "unknown"],
                "tags": "" if comment else "unknown",
                "body": line,
            }

        entries.append(data)

    return entries


def filter_parse_lyrics_lines(lines: list[dict], tag_types: list | str) -> list[dict]:
    """
    filter all lyrics line to only contain given tags

    :param lines: list returned by `parse_lyrics_lines`
    :param tag_types: list or string of tags return should contain
    """

    if isinstance(tag_types, str):
        tag_types = [tag_types]

    found_tags = []

    # line = {"tags", "body", "tag_types"}
    for line in lines:
        group = {"tag_types": [], "tags": []}
        for tag, tag_type in zip(line["tags"], line["tag_types"]):
            if tag_type in tag_types:
                group["tag_types"].append(tag_type)
                group["tags"].append(tag)
                group["body"] = line["body"]

        # filter out no match
        if len(group["tags"]) > 0:
            found_tags.append(group)

    return found_tags


def parse_time_tag(lines: list[dict]) -> list[dict]:
    """
    Filter time-tags from lines and parse them.
    """

    # filter tag-type time
    # format into dict with timestamps

    parsed_times = []
    time_tags = filter_parse_lyrics_lines(lines, "time")

    # line = {"tags", "body", "tag_types"}
    for line in time_tags:
        for tag, tag_type in zip(line["tags"], line["tag_types"]):
            minute, seconds = tag.split(":", 1)

            parsed_times.append(
                {
                    "minute": minute,
                    "seconds": seconds,
                    "body": line["body"],
                }
            )

    return parsed_times


# # # # # # # # # # # # # # # # # # # #
#  Lyrics class for simplified usage  #
# # # # # # # # # # # # # # # # # # # #


class Lyrics:
    SUPPORTED_METATAGS = {
        "ti": "title",
        "ar": "artist",
        "al": "album",
        "au": "author",
        "lr": "lyricist",
        "length": "length",
        "by": "lrc_author",
        "offset": "offset",
        "re": "recorder",
        "tool": "tool",
        "ve": "version",
    }

    lyrics: str
    parsed_lyrics: list[dict]
    meta: dict

    is_synced: bool = False

    def __init__(self, lyrics: str = ""):
        """

        :param lyrics: entire lyrics body
        """

        if lyrics is None:
            raise ValueError("Lyrics can not be None")

        if isinstance(lyrics, list):
            lyrics = lyrics[0]

        prefixes = sorted({"engdesc", "desc"}, key=len, reverse=True)
        for prefix in prefixes:
            if lyrics.startswith(prefix):
                lyrics = lyrics[len(prefix) :]
                break

        self.lyrics = lyrics
        self.meta = {}

        parsed = parse_lyrics_lines(lyrics)

        # translate meta tags
        meta = filter_parse_lyrics_lines(parsed, "meta")
        for line in meta:
            for tag in line["tags"]:
                name, body = tag.split(":", 1)
                name = name.lower()

                dict_name = self.SUPPORTED_METATAGS.get(name, name)
                self.meta[dict_name] = body

        # check if synced or not.
        # not fail-save:
        # If even just one time tag in the entire lyrics gets flagged as synced
        if len(filter_parse_lyrics_lines(parsed, "time")) > 0:
            self.is_synced = True
            self.parsed_lyrics = filter_parse_lyrics_lines(parsed, "time")
        else:
            self.is_synced = False
            self.parsed_lyrics = filter_parse_lyrics_lines(parsed, "unknown")

        # TODO: add support for multilanguage lyrics

    def format_synced_lyrics(self):
        """
        Formats synced lyrics into a list of dicts
        """
        if not self.is_synced:
            raise ValueError(
                "Cannot format synced lyrics if no synced lyrics exist for track.\nPlease use `format_unsynced_lyrics()`"
            )

        offset = int(self.meta.get("offset", 0))  # milliseconds
        lyrics = []

        for entry in parse_time_tag(self.parsed_lyrics):
            time = tag_to_ms(f"{entry['minute']}:{entry['seconds']}") - offset
            # enhanced LRC: text, tag, text, tag, text...
            parts = WORD_TAG.split(entry["body"])
            line = {"time": time, "text": "".join(parts[::2]).strip()}

            words = [{"time": time, "text": parts[0]}] + [
                {"time": tag_to_ms(tag) - offset, "text": text}
                for tag, text in zip(parts[1::2], parts[2::2])
            ]
            words = [word for word in words if word["text"].strip()]

            if len(parts) > 1 and words:
                line["words"] = words

                if not parts[-1].strip():
                    line["end"] = tag_to_ms(parts[-2]) - offset

            lyrics.append(line)

        # line-synced LRC ends with an empty line where the singing stops; word-synced
        # lyrics only carry that as the last line's end, so clients get the same closing line
        last = lyrics[-1] if lyrics else {}
        if last.get("text") and "words" in last:
            end = last.get("end", last["words"][-1]["time"] + 1000)
            lyrics.append({"time": end, "text": ""})

        return lyrics

    def format_unsynced_lyrics(self) -> list[str]:
        """
        return unsynced lyrics.
        If no lyrics provided return empty string.
        """

        lyrics = [item["body"] for item in self.parsed_lyrics]
        return lyrics

    def __bool__(self):
        """
        return True if contains anything
        """
        return bool(self.parsed_lyrics)


# # # # # # # # # # # # # # # # # # # # # # # # # # #
# Path and parse function to get lyrics from track  #
# # # # # # # # # # # # # # # # # # # # # # # # # # #


def _read_lyrics_file(path: Path) -> str:
    """
    Reads a lyrics file as UTF-8, stripping a BOM and replacing undecodable bytes.
    """
    return path.read_text(encoding="utf-8-sig", errors="replace")


def get_lyrics_file(track_path: str | pathlib.Path) -> Lyrics:
    """
    Try to get lyrics from a relative lrc file.

    :param track_path: path of track
    """

    track_path = Path(track_path)
    lyrics_path = track_path.with_suffix(".lrc")
    extended_path = track_path.with_suffix(".rlrc")

    # check paths
    if lyrics_path.exists():
        lyrics = Lyrics(_read_lyrics_file(lyrics_path))
        return lyrics

    elif extended_path.exists():
        lyrics = Lyrics(_read_lyrics_file(extended_path))
        return lyrics

    else:
        return Lyrics()


def get_lyrics_from_duplicates(track_path: str, trackhash: str) -> Lyrics:
    """
    Finds the lyrics from other duplicate tracks

    :param track_path: path of track
    :param trackhash: Track-hash value
    """

    entry = TrackStore.trackhashmap.get(trackhash, None)

    if entry is None:
        return Lyrics()

    for track in entry.tracks:
        if track.trackhash == trackhash and track.filepath != track_path:
            lyrics = get_lyrics_file(track.filepath)

            if lyrics:
                return lyrics

    return Lyrics()


def get_lyrics_from_tags(trackhash: str) -> Lyrics:
    """
    Gets the lyrics from the tags of the track

    :param trackhash:
    """

    entry = TrackStore.trackhashmap.get(trackhash, None)

    if entry is None:
        return Lyrics()

    for track in entry.tracks:
        if "lyrics" in track.extra:
            lyrics = track.extra["lyrics"]
            if lyrics:
                return Lyrics(lyrics)

    return Lyrics("")


def check_lyrics_file(filepath: str, trackhash: str):
    """
    Checks if the lyrics file exists for a track
    """

    lyrics_file = Path(filepath).with_suffix(".lrc")
    if lyrics_file.exists:
        return True

    entry = TrackStore.trackhashmap.get(trackhash, None)

    if entry is None:
        return False

    for track in entry.tracks:
        if track.trackhash == trackhash and track.filepath != filepath:
            lyrics_file = Path(track.filepath).with_suffix(".lrc")

            if lyrics_file.exists():
                return True

    return False
