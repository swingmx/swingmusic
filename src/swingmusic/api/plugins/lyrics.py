from flask_openapi3 import Tag
from flask_openapi3 import APIBlueprint
from pydantic import Field
from swingmusic.api.apischemas import TrackHashSchema
from swingmusic.config import UserConfig
from swingmusic.plugins.lyrics import Lyrics
from swingmusic.premium import CloudError, LicenseError
from swingmusic.settings import Defaults

bp_tag = Tag(name="Lyrics Plugin", description="Lyrics finder plugin")
api = APIBlueprint(
    "lyricsplugin", __name__, url_prefix="/plugins/lyrics", abp_tags=[bp_tag]
)


class LyricsSearchBody(TrackHashSchema):
    title: str = Field(description="The track title ", example=Defaults.API_TRACKNAME)
    artist: str = Field(
        description="The track artist ", example=Defaults.API_ARTISTNAME
    )
    album: str = Field(
        description="The track track album ", example=Defaults.API_ALBUMNAME
    )
    filepath: str = Field(
        description="Track filepath to save the lyrics file relative to",
        example="/home/cwilvx/temp/crazy song.mp3",
    )
    wbw: bool = Field(False, description="Only return word-by-word lyrics")


@api.post("/search")
def search_lyrics(body: LyricsSearchBody):
    """
    Find lyrics for a track online
    """
    trackhash = body.trackhash

    from swingmusic.store.tracks import TrackStore

    tracks = TrackStore.get_tracks_by_filepaths([body.filepath])
    if not tracks:
        return {"trackhash": trackhash, "lyrics": None}

    track = tracks[0]

    def found_response(found):
        lyrics, source = found
        # older clients read "lyrics" as synced lines only
        return {
            "trackhash": trackhash,
            "lyrics": lyrics.format_synced_lyrics() if lyrics.is_synced else None,
            "unsynced": None if lyrics.is_synced else lyrics.format_unsynced_lyrics(),
            "synced": lyrics.is_synced,
            "source": source,
        }, 200

    # "only display verified lyrics" keeps the cloud first
    cloud_first = UserConfig().trustCloudLyrics

    if body.wbw:
        found = None if cloud_first else Lyrics().download_lyrics(track, wbw=True)
        return found_response(found) if found else {"trackhash": trackhash, "lyrics": None}

    found = None if cloud_first else Lyrics().download_lyrics(track)
    if found and found[0].is_synced:
        return found_response(found)

    try:
        from swingmusic.premium.plugins.lyrics import CloudLyricsPlugin

        lrc, _ = CloudLyricsPlugin().get_lyrics(track)
        if lrc:
            return {
                "trackhash": trackhash,
                "lyrics": lrc.format_synced_lyrics(),
                "synced": True,
                "source": "cloud",
            }, 200

    except CloudError as e:
        print(f"Error getting lyrics from cloud server: {e}")

        if e.status_code == 404 and UserConfig().trustCloudLyrics:
            return {"trackhash": trackhash, "lyrics": None, "source": "cloud"}, 404
        else:
            pass
    except LicenseError as e:
        print("Error getting lyrics from cloud server: ", e)
        pass

    if cloud_first:
        found = Lyrics().download_lyrics(track)

    if not found:
        return {"trackhash": trackhash, "lyrics": None}

    return found_response(found)
