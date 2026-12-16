import os
import threading
import time
from typing import Any
from flask_jwt_extended import current_user
from flask_openapi3 import Tag
from flask_openapi3 import APIBlueprint

from dataclasses import asdict
from pydantic import BaseModel, Field

from swingmusic.premium import (
    CloudError,
    CloudClient,
    LicenseError,
    CloudAuthError,
    LicenseManager,
)
from swingmusic.config import UserConfig
from swingmusic.settings import Metadata
from swingmusic.db.userdata import PluginTable
from swingmusic.store.general import GeneralStore

from swingmusic.api.auth import admin_required
from swingmusic.lib.index import index_everything
from swingmusic.utils.paths import normalize_paths
from swingmusic.utils.auth import get_current_userid
from swingmusic.utils.hardware_id import get_device_id, get_device_name

# Config keys returned by GET /notsettings
PUBLIC_SETTINGS = (
    "serverId",
    "usersOnLogin",
    "rootDirs",
    "excludeDirs",
    "artistSeparators",
    "artistSplitIgnoreList",
    "genreSeparators",
    "extractFeaturedArtists",
    "removeProdBy",
    "removeRemasterInfo",
    "mergeAlbums",
    "cleanAlbumTitle",
    "showAlbumsAsSingles",
    "enablePeriodicScans",
    "scanInterval",
    "enableWatchdog",
    "showPlaylistsInFolderView",
    "enablePlugins",
    "lastfmApiKey",
    "lastfmApiSecret",
    "artistArticleAwareSorting",
    "trustCloudLyrics",
    "classicalEnabled",
    "remoteControlEnabled",
    "remoteIdleMinutes",
    "artistSortingArticles",
)

# Error payload returned by premium-gated endpoints when the compiled
# premium module is not shipped in this build (free-tier / OSS clone).
_PREMIUM_UNAVAILABLE = (
    {"error": "Premium features are not available in this build"},
    501,
)

bp_tag = Tag(name="Settings", description="Customize stuff")
api = APIBlueprint("settings", __name__, url_prefix="/notsettings", abp_tags=[bp_tag])


def get_child_dirs(parent: str, children: list[str]):
    """Returns child directories in a list, given a parent directory"""

    return [_dir for _dir in children if _dir.startswith(parent) and _dir != parent]


class AddRootDirsBody(BaseModel):
    new_dirs: list[str] = Field(
        description="The new directories to add",
        example=["/home/user/Music", "/home/user/Downloads"],
    )
    removed: list[str] = Field(
        description="The directories to remove",
        example=["/home/user/Downloads"],
    )


@api.post("/add-root-dirs")
@admin_required()
def add_root_dirs(body: AddRootDirsBody):
    """
    Add custom root directories to the database.
    """
    new_dirs = body.new_dirs
    removed_dirs = body.removed

    config = UserConfig()
    db_dirs = [*config.rootDirs]

    for dir in removed_dirs:
        try:
            db_dirs.remove(dir)
        except ValueError:
            pass

    final_paths = [*db_dirs, *new_dirs]
    config.rootDirs = normalize_paths(final_paths)
    config.save()

    index_everything()
    GeneralStore.root_dirs_set = True

    return {"root_dirs": config.rootDirs}


@api.get("/get-root-dirs")
def get_root_dirs():
    """
    Get root directories
    """
    return {"dirs": UserConfig().rootDirs}


@api.get("")
def get_all_settings():
    """
    Get all settings
    """
    full_config = asdict(UserConfig())
    config = {key: full_config[key] for key in PUBLIC_SETTINGS}

    # Convert sets to lists for JSON serialization
    for key, value in config.items():
        if isinstance(value, set):
            config[key] = sorted(list(value))

    config["plugins"] = [p for p in PluginTable.get_all()]
    config["version"] = Metadata.version

    if config["version"] == "0.0.0":
        # fallback to version.txt (useful for docker builds)
        config["version"] = open("version.txt", "r").read().strip()

    # only return lastfmSessionKey for the current user
    config["lastfmSessionKey"] = full_config["lastfmSessionKeys"].get(
        str(get_current_userid()), ""
    )

    # add device name to config
    config["inDocker"] = os.environ.get("SWINGMUSIC_IN_DOCKER") == "1"
    config["deviceName"] = get_device_name()
    config["deviceId"] = get_device_id()
    license_info = LicenseManager().get_license_info() if LicenseManager else None
    if license_info and "admin" not in current_user["roles"]:
        license_info = {"license": {"status": license_info["license"].get("status")}}

    config["licenseInfo"] = license_info

    return config


class SetSettingBody(BaseModel):
    key: str = Field(
        description="The setting key",
        example="artist_separators",
    )
    value: Any = Field(
        description="The setting value",
        example=",",
    )

@api.get("/trigger-scan")
@admin_required()
def trigger_scan_get():
    """
    Triggers scan for new music (deprecated, use /trigger-scan POST instead).
    
    For already indexed files, will only re-scan changed files.
    """
    index_everything(full_scan=False)
    return {"msg": "Scan triggered!"}

class TriggerScanBody(BaseModel):
    full_scan: bool = Field(
        description="Whether to perform a full scan of the root directories",
        example=False,
    )

@api.post("/trigger-scan")
@admin_required()
def trigger_scan(body: TriggerScanBody):
    """
    Triggers scan for new music
    """
    index_everything(full_scan=body.full_scan)
    return {"msg": "Scan triggered!"}


class UpdateConfigBody(BaseModel):
    key: str = Field(
        description="The setting key",
        example="usersOnLogin",
    )
    value: Any = Field(
        description="The setting value",
        example=False,
    )


@api.put("/update")
@admin_required()
def update_config(body: UpdateConfigBody):
    """
    Update the config file
    """
    config = UserConfig()
    if body.key == "artistSeparators":
        body.value = body.value.split(",")

    setattr(config, body.key, body.value)

    # INFO: Rebuild stores when these settings are updated
    reset_stores_lists = {
        "artistSeparators",
        "artistSplitIgnoreList",
        "removeProdBy",
        "removeRemasterInfo",
        "mergeAlbums",
        "cleanAlbumTitle",
        "showAlbumsAsSingles",
    }

    if body.key in reset_stores_lists:
        index_everything()

    if body.key == "classicalEnabled":
        _apply_classical_setting(bool(body.value))

    return {
        "msg": "Config updated!",
    }


def _apply_classical_setting(enabled: bool) -> None:
    """
    Clear the classical index when classical is turned off, and rebuild it
    in the background when it is turned on with a valid license.
    """
    from swingmusic.premium import ClassicalStore, classical_available

    if ClassicalStore is None:
        return
    if not enabled:
        ClassicalStore.clear()
        return
    if not classical_available():
        return

    def load():
        try:
            ClassicalStore.load_albums(str(time.time()))
        except (LicenseError, CloudError) as e:
            print("Classical: rebuild failed:", e)

    threading.Thread(target=load, name="classical-load", daemon=True).start()


class RegisterLicenseBody(BaseModel):
    license_key: str = Field(
        description="The 40 character license key",
        example="SMX-XXXX-XXXX-XXXX-XXXX",
    )
    device_name: str = Field(
        description="Human-readable device name",
        example="MacBook Pro",
    )


@api.post("/license/register")
@admin_required()
def register_license(body: RegisterLicenseBody):
    """
    Register this device with a license key.

    Activates premium features for this device.
    Each license supports up to 3 devices.
    """
    if LicenseManager is None:
        return _PREMIUM_UNAVAILABLE

    try:
        manager = LicenseManager()
        result = manager.register(body.license_key, body.device_name)

        return {
            "msg": "License activated successfully",
            "license": result.get("user"),
            "customer": result.get("customer"),
            "devices": result.get("devices"),
        }
    except CloudAuthError as e:
        return {"error": str(e)}, e.status_code or 400
    except CloudError as e:
        return {"error": str(e)}, e.status_code or 500
    except LicenseError as e:
        return {"error": str(e)}, 400


@api.get("/license/status")
@admin_required()
def get_license_status():
    """
    Get current license status.

    Returns license info if registered, or null if not.
    """
    if LicenseManager is None:
        return _PREMIUM_UNAVAILABLE

    try:
        manager = LicenseManager()
        info = manager.get_license_info()
    except LicenseError as e:
        return {
            "error": str(e),
            "redirect_url": CloudClient.CLIENT_REDIRECT_URL,
            "client_id": CloudClient.CLIENT_ID,
        }, 400

    if not info:
        return {
            "error": "No license found",
            "redirect_url": CloudClient.CLIENT_REDIRECT_URL,
            "client_id": CloudClient.CLIENT_ID,
        }, 404

    return {
        **info,
        "redirect_url": CloudClient.CLIENT_REDIRECT_URL,
        "client_id": CloudClient.CLIENT_ID,
    }, 200


@api.post("/license/github/login")
@admin_required()
def start_github_login():
    """
    Start a GitHub sponsor login for this device.

    Returns the GitHub URL to open. The link is single-use and expires in
    a few minutes.
    """
    if CloudClient is None:
        return _PREMIUM_UNAVAILABLE

    try:
        url = CloudClient().github_login_url(get_device_id(), get_device_name()[:50])
    except CloudError as e:
        return {"error": str(e)}, e.status_code or 500

    return {"url": url}


# @api.delete("/license/deactivate")
# @admin_required()
# def deactivate_license():
#     """
#     Deactivate the license on this device.

#     Clears local license state. Does not revoke the device from the server.
#     """
#     manager = LicenseManager()
#     manager.deactivate()

#     return {"msg": "License deactivated"}


class DeviceIdPath(BaseModel):
    device_id: str = Field(
        description="The device ID to revoke",
        example="a1b2c3d4e5f67890",
    )


@api.delete("/license/device/<device_id>")
@admin_required()
def revoke_device(path: DeviceIdPath):
    """
    Revoke a device from the license.

    Can revoke any device on your license, including yourself.
    """
    if LicenseManager is None or CloudClient is None:
        return _PREMIUM_UNAVAILABLE

    device_id = path.device_id

    try:
        client = CloudClient()
        result = client.revoke_device(device_id)

        # if the device is the current device, deactivate the license
        if device_id == get_device_id():
            manager = LicenseManager()
            manager.deactivate()

        # Re-validate to update local state
        manager = LicenseManager()
        try:
            manager.validate()
        except LicenseError:
            pass  # State already updated

        return {
            "msg": "Device revoked",
            "revoked": result.get("revoked"),
            "devices": result.get("devices"),
        }
    except CloudAuthError as e:
        return {"error": str(e)}, e.status_code or 400
    except CloudError as e:
        return {"error": str(e)}, e.status_code or 500
