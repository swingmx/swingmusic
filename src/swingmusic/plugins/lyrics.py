import json
import re
import time
from pathlib import Path

import requests

from swingmusic.db.userdata import PluginTable
from swingmusic.lib.lyrics import Lyrics as ParsedLyrics
from swingmusic.models import Track
from swingmusic.plugins import Plugin, plugin_method
from swingmusic.settings import Metadata


def lrc_tag(ms: float, word: bool = False) -> str:
    minutes, rest = divmod(max(round(ms), 0), 60_000)
    tag = f"{minutes:02d}:{rest // 1000:02d}.{rest % 1000:03d}"
    return f"<{tag}>" if word else f"[{tag}]"


class LyricsProvider:
    """
    Base class for lyrics providers. Subclass it and add an instance to `Lyrics.providers`.
    """

    name: str

    def get_lrc(self, track: Track, wbw: bool = False) -> str | None:
        """
        Returns the track's lyrics as LRC text, or None when there are none.
        With `wbw`, returns word-by-word lyrics or None.

        Word-by-word lyrics are enhanced LRC: [mm:ss.xxx]<mm:ss.xxx>word <mm:ss.xxx>word<mm:ss.xxx>
        Unsynced lyrics are plain text.
        """
        raise NotImplementedError


LYRICSFILE_ROW = re.compile(r"^(- |  - |  |    )(text|start_ms|end_ms): (.*)$")


def _yaml_scalar(raw: str) -> str:
    if raw[:1] == '"':
        return json.loads(raw)

    if raw[:1] == "'":
        if len(raw) < 2 or raw[-1] != "'":
            raise ValueError(raw)
        return raw[1:-1].replace("''", "'")

    return raw


def lyricsfile_to_lrc(document: str) -> str | None:
    """
    Converts the word timings of an LRCLIB Lyricsfile to enhanced LRC.
    """
    # shortcut: reads only the row shapes LRCLIB's own serializer writes, anything else
    # returns None (caller falls back to line-synced). Use a YAML parser if that misses often.
    lines: list[dict] = []
    in_lines = False

    try:
        for row in document.splitlines():
            if not row.startswith((" ", "-")):
                in_lines = row.startswith("lines:")
                continue

            match = LYRICSFILE_ROW.match(row) if in_lines else None
            if not match:
                continue

            indent, key, value = match.groups()
            target = lines if indent == "- " else lines[-1]["words"]

            if key == "text":
                entry = {"text": _yaml_scalar(value).replace("\n", " ")}
                if indent == "- ":
                    entry["words"] = []
                target.append(entry)
            elif len(indent) == 2:
                lines[-1]["end" if key == "end_ms" else "time"] = int(value)
            elif key == "start_ms":
                target[-1]["time"] = int(value)

        return "\n".join(
            lrc_tag(line["time"])
            + (
                "".join(lrc_tag(word["time"], word=True) + word["text"] for word in line["words"])
                # a closing tag is where the last word ends
                + (lrc_tag(line["end"], word=True) if "end" in line else "")
                if line["words"]
                else line["text"]
            )
            for line in lines
        ) or None
    except (ValueError, KeyError, IndexError):
        return None


class LrcLib(LyricsProvider):
    name = "lrclib"
    ROOT_URL = "https://lrclib.net/api/"

    def __init__(self) -> None:
        self.session = requests.Session()
        self.retry_at = 0.0

    def _get(self, path: str, params: dict):
        if time.time() < self.retry_at:
            return None

        try:
            response = self.session.get(
                self.ROOT_URL + path,
                params=params,
                timeout=10,
                headers={
                    "User-Agent": f"SwingMusic v{Metadata.version} (https://github.com/swingmx/swingmusic)"
                },
            )
        except requests.RequestException:
            return None

        if response.status_code in (429, 503):
            retry_after = response.headers.get("Retry-After", "")
            self.retry_at = time.time() + (int(retry_after) if retry_after.isdigit() else 60)
            return None

        try:
            return response.json() if response.ok else None
        except ValueError:
            return None

    def get_lrc(self, track: Track, wbw: bool = False) -> str | None:
        if not track.artists:
            return None

        query = {"track_name": track.title, "artist_name": track.artists[0]["name"]}
        record = self._get(
            "get", {**query, "album_name": track.og_album, "duration": track.duration}
        )

        if not record or (wbw and not record.get("hasWordSync")):
            results = self._get("search", query) or []
            record = min(
                (
                    r
                    for r in results
                    if abs((r.get("duration") or 0) - track.duration) <= 2
                    and (r.get("hasWordSync") or not wbw)
                ),
                key=lambda r: (not r.get("hasWordSync"), not r.get("syncedLyrics")),
                default=None,
            )

        if not record or record.get("instrumental"):
            return None

        if record.get("hasWordSync"):
            lrc = lyricsfile_to_lrc(record.get("lyricsfile") or "")
            if lrc:
                return lrc

        if wbw:
            return None

        return record.get("syncedLyrics") or record.get("plainLyrics")


class Lyrics(Plugin):
    providers: list[LyricsProvider] = [LrcLib()]
    # trackhash -> when a word-by-word search last found nothing
    wbw_misses: dict[str, float] = {}
    WBW_RETRY_AFTER = 24 * 60 * 60

    def __init__(self) -> None:
        super().__init__("lyrics_finder", "Lyrics finder")
        plugin = PluginTable.get_by_name("lyrics_finder")
        self.set_active(bool(plugin and int(plugin.active)))

    @plugin_method
    def download_lyrics(
        self, track: Track, wbw: bool = False
    ) -> tuple[ParsedLyrics, str] | None:
        """
        Returns the first provider's lyrics and its name, and saves them next to the track.
        With `wbw`, only word-by-word lyrics count.
        """
        if wbw and time.time() - self.wbw_misses.get(track.trackhash, 0) < self.WBW_RETRY_AFTER:
            return None

        for provider in self.providers:
            lrc = provider.get_lrc(track, wbw)
            lyrics = ParsedLyrics(lrc or "")

            if not lyrics:
                continue

            path = Path(track.filepath).with_suffix(".lrc")
            if lyrics.is_synced or not path.exists():
                try:
                    path.write_text(lrc, encoding="utf-8")
                except OSError:
                    pass

            return lyrics, provider.name

        if wbw:
            self.wbw_misses[track.trackhash] = time.time()

        return None
