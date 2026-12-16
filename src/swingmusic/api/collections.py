"""
Contains all the collection routes.
"""

import io
import logging
import time
from typing import Any

from flask import request
from flask_openapi3 import Tag
from flask_openapi3 import APIBlueprint
from PIL import Image
from pydantic import BaseModel, Field

from swingmusic.db.userdata import CollectionTable
from swingmusic.lib import artistimages
from swingmusic.lib.pagelib import (
    collection_image_path,
    collection_tracks,
    recover_page_items,
    refresh_collection_image,
    remove_page_items,
    save_collection_image,
    validate_page_items,
)
from swingmusic.serializers.track import serialize_tracks
from swingmusic.utils.threading import background
from swingmusic.utils.auth import get_current_userid

log = logging.getLogger(__name__)
bp_tag = Tag(name="Collections", description="Collections")
api = APIBlueprint(
    "collections", __name__, url_prefix="/collections", abp_tags=[bp_tag]
)


class CreateCollectionBody(BaseModel):
    name: str = Field(description="The name of the collection")
    description: str = Field(description="The description of the collection")
    items: list[dict[str, Any]] = Field(
        description="The items to add to the collection",
        json_schema_extra={"example": [{"type": "album", "hash": "1234567890"}]},
    )


@api.post("")
def create_collection(body: CreateCollectionBody):
    """
    Create a new collection.
    """
    items = validate_page_items(body.items, existing=[])

    if len(items) == 0:
        return {"error": "No items to add"}, 400

    payload = {
        "name": body.name,
        "items": items,
        "userid": get_current_userid(),
        "extra": {
            "description": body.description,
            "last_updated": time.time(),
        },
    }

    payload["id"] = CollectionTable.insert_one(payload).lastrowid
    background(refresh_collection_image)(payload)

    return {"message": "collection created"}, 201


class GetCollectionsQuery(BaseModel):
    # as the playlists list's flag: the light copy a menu asks for
    light: bool = Field(False, description="Leave out each collection's items, for a client that only lists them")


@api.get("")
def get_collections(query: GetCollectionsQuery):
    """
    Get all collections.
    """
    collections = sorted(
        CollectionTable.get_all(),
        key=lambda c: ((c["extra"] or {}).get("last_updated", 0), c["id"]),
        reverse=True,
    )
    if query.light:
        return [{k: v for k, v in c.items() if k != "items"} for c in collections]

    return collections


class AddCollectionItemBody(BaseModel):
    item: dict[str, Any] = Field(
        description="The item to add to the collection",
        json_schema_extra={"example": {"type": "album", "hash": "1234567890"}},
    )


class CollectionImageQuery(BaseModel):
    image: bool = Field(False, description="Redraw the image now and return it, for a client showing the collection")


def _redraw(collection: dict[str, Any], now: bool) -> dict[str, Any]:
    """
    Redraws the collection's grid: now, returning its image fields, or in the background.
    """
    if not now:
        background(refresh_collection_image)(collection)
        return {}

    refresh_collection_image(collection)
    return {"extra": collection["extra"]}


class AddCollectionItemPath(BaseModel):
    collection_id: int = Field(
        description="The ID of the collection to add items to",
        json_schema_extra={"example": 1},
    )


@api.post("/<int:collection_id>/items")
def add_collection_item(path: AddCollectionItemPath, body: AddCollectionItemBody, query: CollectionImageQuery):
    """
    Add an item to a collection.
    """
    collection = CollectionTable.get_by_id(path.collection_id)

    if collection is None:
        return {"error": "Collection not found"}, 404

    new_items = validate_page_items([body.item], existing=collection["items"])

    if len(new_items) == 0:
        return {"error": "items already in collection"}, 400

    collection["items"].extend(new_items)
    CollectionTable.update_items(collection["id"], collection["items"])

    return {"message": "Items added to collection", **_redraw(collection, query.image)}


class RemoveCollectionItemBody(BaseModel):
    item: dict[str, Any] = Field(
        description="The item to remove from the collection",
        json_schema_extra={"example": {"type": "album", "hash": "1234567890"}},
    )


class RemoveCollectionItemPath(BaseModel):
    collection_id: int = Field(
        description="The ID of the collection to remove items from"
    )


@api.delete("/<int:collection_id>/items")
def remove_collection_item(
    path: RemoveCollectionItemPath, body: RemoveCollectionItemBody, query: CollectionImageQuery
):
    """
    Remove an item from a collection.
    """
    collection = CollectionTable.get_by_id(path.collection_id)

    if collection is None:
        return {"error": "Collection not found"}, 404

    collection["items"] = remove_page_items(collection["items"], body.item)
    CollectionTable.update_items(collection["id"], collection["items"])

    return {"message": "Item removed from collection", **_redraw(collection, query.image)}


class GetCollectionBody(BaseModel):
    collection_id: int = Field(description="The ID of the collection to get")


@api.get("/<int:collection_id>")
def get_collection(path: GetCollectionBody):
    """
    Get a collection.
    """
    collection = CollectionTable.get_by_id(path.collection_id)
    if not collection:
        return {"error": "Collection not found"}, 404

    items = recover_page_items(collection["items"])
    return {
        "id": collection["id"],
        "name": collection["name"],
        "items": items,
        "extra": collection["extra"],
    }


class UpdateCollectionBody(BaseModel):
    name: str = Field(description="The name of the collection")
    description: str = Field(
        description="The description of the collection", default=""
    )


@api.put("/<int:collection_id>")
def update_collection(path: GetCollectionBody, body: UpdateCollectionBody):
    """
    Update a collection.
    """
    collection = CollectionTable.get_by_id(path.collection_id)
    if not collection:
        return {"error": "Collection not found"}, 404

    payload = {
        "id": path.collection_id,
        "name": body.name,
        "extra": {**collection["extra"], "description": body.description},
    }

    CollectionTable.update_one(payload)
    return payload


@api.get("/<int:collection_id>/tracks")
def get_collection_tracks(path: GetCollectionBody):
    """
    Get a collection's tracks.

    The tracks of every item, in item order.
    """
    collection = CollectionTable.get_by_id(path.collection_id)
    if not collection:
        return {"error": "Collection not found"}, 404

    return {"tracks": serialize_tracks(collection_tracks(collection["items"]))}


def _save_image(collection: dict, image: bytes):
    try:
        save_collection_image(collection, io.BytesIO(image))
    except (OSError, Image.DecompressionBombError):
        log.exception("Could not save the image of collection %s", collection["id"])


class CollectionImageForm(BaseModel):
    use_grid: bool = Field(False, description="Replace a custom image with the item grid")


@api.post("/<int:collection_id>/image")
def set_collection_image(path: GetCollectionBody, form: CollectionImageForm):
    """
    Set a collection's image.

    Sent as multipart, with the new image as an `image` file, or `use_grid` to go back to the item grid.
    """
    collection = CollectionTable.get_by_id(path.collection_id)
    if not collection:
        return {"error": "Collection not found"}, 404

    upload = request.files.get("image")
    if upload:
        image = upload.stream.read(artistimages.MAX_IMAGE_BYTES + 1)
        if len(image) > artistimages.MAX_IMAGE_BYTES:
            return {"error": "Image is larger than 15MB"}, 413

        try:
            artistimages.check_image(image)
        except (OSError, Image.DecompressionBombError):
            return {"error": "Invalid image"}, 400

        background(_save_image)(collection, image)
    else:
        refresh_collection_image(collection, use_grid=form.use_grid)

    return {"extra": collection["extra"]}


class DeleteCollectionPath(BaseModel):
    collection_id: int = Field(description="The ID of the collection to delete")


@api.delete("/<int:collection_id>")
def delete_collection(path: DeleteCollectionPath):
    """
    Delete a collection.
    """
    if CollectionTable.get_by_id(path.collection_id):
        collection_image_path(path.collection_id).unlink(missing_ok=True)

    CollectionTable.delete_by_id(path.collection_id)
    return {"message": "Collection deleted"}
