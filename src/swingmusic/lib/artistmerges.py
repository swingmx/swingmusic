"""
Artists merged into other artists.
"""

import json
from functools import lru_cache
from pathlib import Path

from swingmusic.lib.displaynames import read_names
from swingmusic.settings import Paths
from swingmusic.utils.hashing import create_hash


@lru_cache(maxsize=1024)
def artisthash(name: str) -> str:
    return create_hash(name, decode=True)


class ArtistMerges:
    """
    Merge rules as {source artisthash: target artist name}, saved in the config dir.
    """

    rules: dict[str, str] = {}

    @staticmethod
    def path() -> Path:
        return Paths().config_dir / "artist_merges.json"

    @classmethod
    def load(cls):
        cls.rules = read_names(cls.path())

    @classmethod
    def hashes(cls) -> dict[str, str]:
        """
        Returns the rules as {source artisthash: target artisthash}.
        """
        return {source: artisthash(name) for source, name in cls.rules.items()}

    @classmethod
    def add(cls, source: str, target: str):
        """
        Saves a rule merging the source artisthash into the target name.
        Artists already merged into the source follow it to the target.
        """
        rules = {
            h: target if artisthash(name) == source else name
            for h, name in cls.rules.items()
        }
        rules[source] = target

        cls.path().write_text(
            json.dumps(rules, indent=4, ensure_ascii=False), encoding="utf-8"
        )
        cls.rules = rules

    @classmethod
    def resolve(cls, artists: list[dict[str, str]]) -> list[dict[str, str]]:
        """
        Returns the artists with merged ones replaced by their targets and
        duplicates removed, or the same list when no rule applies.
        """
        if not any(a["artisthash"] in cls.rules for a in artists):
            return artists

        resolved: dict[str, dict[str, str]] = {}
        for artist in artists:
            name = cls.rules.get(artist["artisthash"])
            if name is not None:
                artist = {"name": name, "artisthash": artisthash(name)}

            resolved.setdefault(artist["artisthash"], artist)

        return list(resolved.values())
