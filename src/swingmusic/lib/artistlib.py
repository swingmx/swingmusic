import json
import os
import random
import time
from typing import Any
import urllib
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path

import requests
from PIL import Image, PngImagePlugin, UnidentifiedImageError
from requests.exceptions import ConnectionError as RequestConnectionError
from requests.exceptions import ReadTimeout

from swingmusic import settings
from swingmusic.models.artist import Artist
from swingmusic.store.artists import ArtistStore
from swingmusic.utils.hashing import create_hash
from swingmusic.utils.progressbar import tqdm

LARGE_ENOUGH_NUMBER = 100
PngImagePlugin.MAX_TEXT_CHUNK = LARGE_ENOUGH_NUMBER * (1024**2)
# https://stackoverflow.com/a/61466412

# INFO: Artists with no image online are looked up again after this many seconds
IMAGE_MISS_RETRY_AFTER = 14 * 24 * 60 * 60


def lookup_artist_image_link(artist: str) -> tuple[bool, str | None]:
    """
    Returns whether the lookup got an answer, and the artist image url if one matched.
    """
    response: requests.Response | None = None

    def make_request():
        query = urllib.parse.quote(artist)  # type: ignore
        url = f"https://api.deezer.com/search/artist?q={query}"
        user_agents = [
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36",
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/14.0 Safari/605.1.15",
            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/92.0.4515.107 Safari/537.36",
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:90.0) Gecko/20100101 Firefox/90.0",
            "Mozilla/5.0 (iPhone; CPU iPhone OS 14_6 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/14.0 Mobile/15E148 Safari/604.1",
        ]
        headers = {
            "User-Agent": random.choice(user_agents),
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "en-US,en;q=0.9",
            "Referer": "https://www.deezer.com/",
            "Origin": "https://www.deezer.com",
        }
        return requests.get(url, headers=headers, timeout=30)

    for attempt in range(5):
        try:
            response = make_request()
            try:
                data = response.json()
            except requests.exceptions.JSONDecodeError:
                return False, None

            for res in data["data"]:
                res_hash = create_hash(res["name"], decode=True)
                artist_hash = create_hash(artist, decode=True)

                # INFO: Deezer serves its stock silhouette from a url with no image hash
                if res_hash == artist_hash and "/artist//" not in res["picture_big"]:
                    return True, str(res["picture_big"])

            return True, None
        except (RequestConnectionError, ReadTimeout, IndexError, KeyError):
            if attempt == 4:
                print("Failed to get artist image link  ")

            if attempt <= 4:
                time.sleep(10)
            else:
                return False, None

        # except (IndexError, KeyError):
        #     print(f"Encountered index/key error in attempt {attempt}")
        #     if response is not None:
        #         print(response.headers)

        #     return None

    return False, None


def get_artist_image_link(artist: str):
    """
    Returns an artist image url.
    """
    return lookup_artist_image_link(artist)[1]


# TODO: Move network calls to utils/network.py
class DownloadImage:
    def __init__(self, url: str, name: str) -> None:
        img = self.download(url)

        if img is None:
            return

        sm_path = settings.Paths().sm_artist_img_path / name
        lg_path = settings.Paths().lg_artist_img_path / name
        md_path = settings.Paths().md_artist_img_path / name

        entries = [
            (lg_path, None),  # save in the original size
            (sm_path, settings.Defaults.SM_ARTIST_IMG_SIZE),
            (md_path, settings.Defaults.MD_ARTIST_IMG_SIZE),
        ]

        self.save_img(img, entries)

    @staticmethod
    def download(url: str) -> Image.Image | None:
        """
        Downloads the image from the url.
        Retries after 10 seconds on a connection error.
        """
        for attempt in range(2):
            try:
                response = requests.get(url, timeout=10)
                return Image.open(BytesIO(response.content))
            except (RequestConnectionError, requests.Timeout, ReadTimeout):
                if attempt == 0:
                    time.sleep(10)
                else:
                    return None
            except UnidentifiedImageError:
                return None

    @staticmethod
    def save_img(img: Image.Image, entries: list[tuple[Path, int | None]]):
        """
        Saves the image to the destinations.
        """
        ratio = img.width / img.height
        for entry in entries:
            path, size = entry

            if size is None:
                img.save(path, format="webp")
                continue

            img.resize((size, int(size / ratio)), Image.Resampling.LANCZOS).save(
                path, format="webp"
            )


class CheckArtistImages:
    def __init__(self):
        # read all files in the artist image folder
        storeArtists = ArtistStore.get_flat_list()
        path = settings.Paths().sm_artist_img_path
        processed = set(i.replace(".webp", "") for i in os.listdir(path))

        misses = self.read_misses()
        now = time.time()

        unprocessed = [
            artist
            for artist in storeArtists
            if artist.artisthash not in processed
            and now - misses.get(artist.artisthash, 0) > IMAGE_MISS_RETRY_AFTER
        ]

        if not unprocessed:
            return

        num_workers = max(1, (os.cpu_count() or 1) // 2)

        with ThreadPoolExecutor(max_workers=num_workers) as executor:
            results = list(
                tqdm(
                    executor.map(self.download_image, unprocessed),
                    total=len(unprocessed),
                    desc="Downloading missing artist images",
                )
            )

        for artist, found in zip(unprocessed, results):
            if found is False:
                misses[artist.artisthash] = now
            elif found:
                misses.pop(artist.artisthash, None)

        self.write_misses(misses)

    @staticmethod
    def misses_path() -> Path:
        return settings.Paths().artist_img_path / "misses.json"

    @classmethod
    def read_misses(cls) -> dict[str, float]:
        """
        Returns {artisthash: last lookup time} for artists that had no image online.
        """
        try:
            with open(cls.misses_path()) as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    @classmethod
    def write_misses(cls, misses: dict[str, float]):
        try:
            with open(cls.misses_path(), "w") as f:
                json.dump(misses, f)
        except OSError:
            pass

    @staticmethod
    def download_image(artist: Artist) -> bool | None:
        """
        Downloads the artist image if it does not exist.

        Returns True if the image exists, False if none was found online, None if the lookup or download failed.
        """
        img_path = (
                settings.Paths().sm_artist_img_path / f"{artist.artisthash}.webp"
        )

        if img_path.exists():
            return True

        answered, url = lookup_artist_image_link(artist.name)

        if url is None:
            return False if answered else None

        DownloadImage(url, name=f"{artist.artisthash}.webp")
        return True if img_path.exists() else None
