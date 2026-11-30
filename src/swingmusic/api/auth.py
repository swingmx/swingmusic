import io
import sqlite3
from functools import wraps
from pathlib import Path

from flask import current_app, jsonify
from flask_jwt_extended import (
    create_access_token,
    create_refresh_token,
    current_user,
    get_jwt_identity,
    jwt_required,
    set_access_cookies,
)
from flask_openapi3 import APIBlueprint, Tag
from PIL import Image
from pydantic import BaseModel, Field

from swingmusic.api.apischemas import FileStorage
from swingmusic.config import UserConfig
from swingmusic.db.userdata import UserTable
from swingmusic.lib import artistimages, avatarlib
from swingmusic.utils.threading import background
from swingmusic.store.general import GeneralStore
from swingmusic.store.homepage import HomepageStore
from swingmusic.utils.auth import (
    check_password,
    hash_password,
    is_reserved_username,
)

bp_tag = Tag(name="Auth", description="Authentication stuff")
api = APIBlueprint("auth", __name__, url_prefix="/auth", abp_tags=[bp_tag])


def admin_required():
    """
    Decorator to require admin role
    """

    def wrapper(fn):
        @wraps(fn)
        def decorator(*args, **kwargs):
            if "admin" not in current_user["roles"]:
                return {"msg": "Only admins can do that!"}, 403
            return fn(*args, **kwargs)

        return decorator

    return wrapper


def create_new_token(user: dict):
    """
    Create a new token response
    """
    access_token = create_access_token(identity=user)
    max_age: int = current_app.config.get("JWT_ACCESS_TOKEN_EXPIRES")

    return {
        "msg": f"Logged in as {user['username']}",
        "accesstoken": access_token,
        "refreshtoken": create_refresh_token(identity=user),
        "maxage": max_age,
    }


class LoginBody(BaseModel):
    username: str = Field(description="The username", example="user0")
    password: str = Field(description="The password", example="password0")


@api.post("/login")
def login(body: LoginBody):
    """
    Authenticate using username and password
    """

    user = UserTable.get_by_username(body.username)

    if user is None:
        return {"msg": "User not found"}, 404

    password_ok, with_legacy = check_password(body.password, user.password)

    if not password_ok:
        return {"msg": "Hehe! invalid password"}, 401

    # INFO: Rehash password if using legacy uuidv4 serverId
    if with_legacy:
        rehashed = hash_password(body.password)
        UserTable.update_one({"id": user.id, "password": rehashed})

    res = create_new_token(user.todict())
    token = res["accesstoken"]
    age = res["maxage"]
    res = jsonify(res)
    set_access_cookies(res, token, max_age=age)

    return res


pair_token = dict()


@api.get("/getpaircode")
def get_pair():
    """
    Get a new pair code to log in to thee Swing Music mobile app
    """
    # INFO: if user is already logged in, create a new pair code
    token = create_new_token(get_jwt_identity())
    key = token["accesstoken"][-6:]

    global pair_token
    pair_token = {
        key: token,
    }

    return {"code": key}


class PairDeviceQuery(BaseModel):
    code: str = Field("", description="The code")


@api.get("/pair")
@jwt_required(optional=True)
def pair_with_code(query: PairDeviceQuery):
    """
    Get an access token by sending a pair code. NOTE: A code can only be used once!
    """
    global pair_token
    token = pair_token.get(query.code, None)

    if token:
        pair_token = {}
        return token

    return {"msg": "Invalid code"}, 400


@api.post("/refresh")
@jwt_required(refresh=True)
def refresh():
    """
    Refresh an access token by sending a refresh token in the Authorization header

    >>> Headers:
    >>> Authorization: Bearer <refresh_token>

    Won't work with cookies!!!
    """
    user = get_jwt_identity()
    return create_new_token(user)


class UpdateProfileBody(BaseModel):
    id: int = Field(0, description="The user id")
    email: str = Field("", description="The email")
    username: str = Field("", description="The username", example="user0")
    password: str = Field("", description="The password", example="password0")
    roles: list[str] = Field(None, description="The roles")


@api.put("/profile/update")
def update_profile(body: UpdateProfileBody):
    """
    Update user profile
    """
    user = {
        "id": body.id,
        "username": body.username,
        "password": body.password,
        "roles": body.roles,
    }

    # the guest account may not perform any update
    if "guest" in current_user["roles"] or is_reserved_username(
        current_user["username"]
    ):
        return {"msg": "Cannot update guest user"}, 400

    if not user["id"]:
        user["id"] = current_user["id"]

    is_admin = "admin" in current_user["roles"]
    if user["id"] != current_user["id"] and not is_admin:
        return {"msg": "You can only update your own profile"}, 403

    target = UserTable.get_by_id(user["id"])
    if target is None:
        return {"msg": "User not found"}, 404

    if "guest" in target.roles or is_reserved_username(target.username):
        return {"msg": "Cannot update guest user"}, 400

    # prevent renaming any account to a reserved username (e.g. "guest")
    if is_reserved_username(user["username"]):
        return {"msg": "Cannot update guest user"}, 400

    if body.roles is not None:
        # only admins can update roles
        if not is_admin:
            return {"msg": "Only admins can update roles"}, 403

        all_users = list(UserTable.get_all())
        if "admin" not in body.roles:
            # check if we're removing the last admin
            admins = [user for user in all_users if "admin" in user.roles]

            if len(admins) == 1 and admins[0].id == user["id"]:
                return {"msg": "Cannot remove the only admin"}, 400

    if user["password"]:
        user["password"] = hash_password(user["password"])

    # remove empty values
    clean_user = {k: v for k, v in user.items() if v}

    # finally, convert roles to json string
    # doing it here to prevent deleting roles from clean user
    # when body.roles is an empty list
    if body.roles is not None:
        clean_user["roles"] = body.roles

    try:
        # return authdb.update_user(clean_user)
        UserTable.update_one(clean_user)
        return UserTable.get_by_id(user["id"]).todict()
    except sqlite3.IntegrityError:
        return {"msg": "Username already exists"}, 400


@api.post("/profile/create")
@jwt_required(optional=True)
def create_user(body: UpdateProfileBody):
    """
    Create a new user
    """
    if is_reserved_username(body.username):
        return {"msg": "Username 'guest' is reserved"}, 400

    # INFO: If there are no existing users in the database, add the new user as admin
    users = UserTable.get_all()
    if not list(users):
        user = {
            "username": body.username,
            "password": hash_password(body.password),
            "roles": ["admin"],
        }
        UserTable.insert_one(user)
        user = UserTable.get_by_username(user["username"])

        # INFO: Update general store
        if user.username == body.username:
            GeneralStore.admin_exists = True

        # INFO: Also return the user home directory.
        # This is used to show the user home directory in the onboarding screen.
        response = {"user": user.todict(), "userhome": str(Path.home().resolve())}
        # return response with cookies
        res = jsonify(response)
        token = create_new_token(user.todict())
        set_access_cookies(res, token["accesstoken"], max_age=token["maxage"])
        return res

    if not current_user or "admin" not in current_user["roles"]:
        return {"msg": "Only admins can do that!"}, 403

    if not body.username or not body.password:
        return {"msg": "Username and password are required"}, 400

    user = {
        "username": body.username,
        "password": hash_password(body.password),
        "roles": [],
    }

    # check if user already exists
    if UserTable.get_by_username(user["username"]):
        return {"msg": "Username already exists"}, 400

    UserTable.insert_one(user)
    user = UserTable.get_by_username(user["username"])

    if user:
        # TODO: Return the user inside a dict and refactor webclient
        HomepageStore.entries["recently_played"].add_new_user(user.id)
        return user.todict()

    return {
        "msg": "Failed to create user",
    }, 500


@api.post("/profile/guest/create")
@admin_required()
def create_guest_user():
    """
    Create a guest user
    """
    # check if guest user already exists
    guest_user = UserTable.get_by_username("guest")

    if guest_user:
        return {
            "msg": "Guest user already exists",
        }, 400

    UserTable.insert_guest_user()
    user = UserTable.get_by_username("guest")

    if user:
        HomepageStore.entries["recently_played"].add_new_user(user.id)

        return {
            "msg": "Guest user created",
        }

    return {
        "msg": "Failed to create guest user",
    }, 500


class DeleteUseBody(BaseModel):
    username: str = Field("", description="The username")


@api.delete("/profile/delete")
@admin_required()
def delete_user(body: DeleteUseBody):
    """
    Delete a user by username
    """
    # prevent admin from deleting themselves
    if body.username == current_user["username"]:
        return {"msg": "Sorry! you cannot delete yourselfu"}, 400

    # prevent deleting the only admin
    users = UserTable.get_all()
    admins = [user for user in users if "admin" in user.roles]
    if len(admins) == 1 and admins[0].username == body.username:
        return {"msg": "Cannot delete the only admin"}, 400

    target = UserTable.get_by_username(body.username)
    UserTable.remove_by_username(body.username)

    if target:
        avatarlib.delete_avatar(target.image)

    return {"msg": f"User {body.username} deleted"}


class UpdateUserImageForm(BaseModel):
    image: FileStorage = Field(description="The image file")


def can_change_image() -> bool:
    return "guest" not in current_user["roles"] and not is_reserved_username(
        current_user["username"]
    )


@api.put("/profile/image")
def update_user_image(form: UpdateUserImageForm):
    """
    Set the logged in user's image
    """
    if not can_change_image():
        return {"msg": "Cannot update guest user"}, 400

    data = form.image.stream.read(avatarlib.MAX_AVATAR_BYTES + 1)
    if len(data) > avatarlib.MAX_AVATAR_BYTES:
        return {"msg": "Image is larger than 5MB"}, 413

    try:
        artistimages.check_image(data)
    except (OSError, Image.DecompressionBombError):
        return {"msg": "Invalid image"}, 400

    filename = avatarlib.new_filename(current_user["id"])
    UserTable.update_one({"id": current_user["id"], "image": filename})
    background(avatarlib.replace_avatar)(data, filename, current_user["image"])

    return UserTable.get_by_id(current_user["id"]).todict()


@api.delete("/profile/image")
def remove_user_image():
    """
    Remove the logged in user's image
    """
    if not can_change_image():
        return {"msg": "Cannot update guest user"}, 400

    UserTable.update_one({"id": current_user["id"], "image": None})
    avatarlib.delete_avatar(current_user["image"])

    return UserTable.get_by_id(current_user["id"]).todict()


@api.get("/logout")
def logout():
    """
    Log out and clear the access token cookie
    """
    res = jsonify({"msg": "Logged out"})
    res.delete_cookie("access_token_cookie")
    return res


class GetAllUsersQuery(BaseModel):
    simplified: bool = Field(
        False, description="Whether to return simplified user data"
    )


@api.get("/users")
@jwt_required(optional=True)
def get_all_users(query: GetAllUsersQuery):
    """
    Get all users (if you're an admin, you will also receive accounts settings)
    """
    config = UserConfig()
    settings = {
        "enableGuest": False,
        "usersOnLogin": config.usersOnLogin,
    }

    res = {
        "settings": {},
        "users": [],
    }

    users = [u for u in UserTable.get_all()]
    is_admin = current_user and "admin" in current_user["roles"]
    settings["enableGuest"] = [
        user for user in users if user.username == "guest"
    ].__len__() > 0

    # if user is admin, also return settings
    if is_admin:
        res = {
            "settings": settings,
        }

    # if is normal user, return empty response
    elif current_user:
        return res

    # if not logged in and showing users on login is disabled, return empty response
    elif (
        not current_user
        and not settings["usersOnLogin"]
        and not settings["enableGuest"]
    ):
        return res

    # remove guest user
    # if not settings["enableGuest"]:
    #     users = [user for user in users if user.username != "guest"]

    if not settings["usersOnLogin"]:
        users = [user for user in users if user.username == "guest"]

    # reverse list to show latest users first
    users = reversed(users)
    if current_user:
        # bring admins to the front
        users = sorted(users, key=lambda x: "admin" in x.roles, reverse=True)
        # bring current user to index 0
        users = sorted(
            users,
            key=lambda x: x.username == current_user["username"],
            reverse=True,
        )
    else:
        # push guest to the end
        users = sorted(users, key=lambda x: x.username == "guest")

    # anonymous callers only get what the login picker needs
    if query.simplified or not current_user:
        res["users"] = [user.todict_simplified() for user in users]
    else:
        res["users"] = [user.todict() for user in users]

    return res


@api.get("/user")
def get_logged_in_user():
    """
    Get logged in user
    """
    return dict(current_user)
