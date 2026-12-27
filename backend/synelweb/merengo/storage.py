"""The customers' files at Cloudinary.

They are uploaded straight from the browser, each with a signature for one
exact file, and stored as "authenticated": without a public address, so they
open only through a short-lived link made here.
"""

import time

import cloudinary.api
import cloudinary.exceptions
import cloudinary.uploader
import requests
from cloudinary.utils import api_sign_request, cloudinary_url, private_download_url

from crm.views import cloudinary_credentials

FOLDER = "merengo"
TYPE = "authenticated"
LINK_SECONDS = 600
# Cloudinary keeps sound among the videos.
RESOURCE_TYPES = {"memory": "image", "place": "image", "model": "image", "audio": "video", "made": "raw"}
IMAGE_FORMATS = "jpg,jpeg,png,webp,avif,heic,heif"
FORMATS = {
    "memory": IMAGE_FORMATS,
    "place": IMAGE_FORMATS,
    "model": IMAGE_FORMATS,
    "audio": "mp3,m4a,aac,wav,ogg,flac",
}


def _account():
    cloud_name, api_key, api_secret = cloudinary_credentials()
    return {"cloud_name": cloud_name, "api_key": api_key, "api_secret": api_secret}


def is_configured():
    return all(_account().values())


def folder(order):
    return f"{FOLDER}/{order.public_id}/"


def sign_upload(file):
    """What the browser needs to upload this one file, valid for an hour."""
    account = _account()
    params = {
        "public_id": file.cloud_id,
        "type": TYPE,
        # A signature cannot be used again to swap the file for another.
        "overwrite": "false",
        "timestamp": str(int(time.time())),
    }
    if file.kind in FORMATS:
        params["allowed_formats"] = FORMATS[file.kind]
    return {
        "url": f"https://api.cloudinary.com/v1_1/{account['cloud_name']}/{RESOURCE_TYPES[file.kind]}/upload",
        "fields": {
            **params,
            "api_key": account["api_key"],
            "signature": api_sign_request(params, account["api_secret"]),
        },
    }


def uploaded(order):
    """What really arrived for an order: {cloud_id: {"format", "bytes"}}."""
    found = {}
    for resource_type in sorted(set(RESOURCE_TYPES.values())):
        page = cloudinary.api.resources(
            resource_type=resource_type, type=TYPE, prefix=folder(order), max_results=500, **_account()
        )
        for item in page.get("resources", []):
            found[item["public_id"]] = {
                "format": item.get("format") or "",
                "bytes": item.get("bytes") or 0,
            }
    return found


def arrived(file):
    """The size of an uploaded file, or None if it is not there."""
    try:
        found = cloudinary.api.resource(
            file.cloud_id, resource_type=RESOURCE_TYPES[file.kind], type=TYPE, **_account()
        )
    except cloudinary.exceptions.NotFound:
        return None
    return found.get("bytes") or 0


def delete_file(file):
    cloudinary.uploader.destroy(
        file.cloud_id, resource_type=RESOURCE_TYPES[file.kind], type=TYPE, invalidate=True, **_account()
    )


def delete_others(order, kept):
    """Delete everything uploaded to an order except these cloud ids, also what never got listed."""
    for file in uploaded(order).keys() - set(kept):
        # Public ids are unique within a type of file only by our naming, so try both.
        for resource_type in set(RESOURCE_TYPES.values()):
            cloudinary.uploader.destroy(
                file, resource_type=resource_type, type=TYPE, invalidate=True, **_account()
            )


def delete_all(order):
    """Delete everything uploaded to an order, also what never got listed."""
    for resource_type in sorted(set(RESOURCE_TYPES.values())):
        cloudinary.api.delete_resources_by_prefix(
            folder(order), resource_type=resource_type, type=TYPE, invalidate=True, **_account()
        )


def private_link(file):
    return private_download_url(
        file.cloud_id,
        file.format,
        resource_type=RESOURCE_TYPES[file.kind],
        type=TYPE,
        expires_at=int(time.time()) + LINK_SECONDS,
        **_account(),
    )


def view_link(file):
    """A small JPEG of a photo, or a song as MP3, whatever was uploaded.

    This address does not expire: only for our own use, and for whoever has
    opened a finished gift with its password.
    """
    size = {} if file.kind == "audio" else {"width": 1200, "height": 1200, "crop": "limit", "quality": "auto"}
    url, _ = cloudinary_url(
        file.cloud_id,
        resource_type=RESOURCE_TYPES[file.kind],
        type=TYPE,
        format="mp3" if file.kind == "audio" else "jpg",
        sign_url=True,
        secure=True,
        cloud_name=_account()["cloud_name"],
        api_secret=_account()["api_secret"],
        **size,
    )
    return url


def made_link(file):
    """The 3D file as it is; does not expire either, so it is for the same people only."""
    url, _ = cloudinary_url(
        file.cloud_id,
        resource_type=RESOURCE_TYPES[file.kind],
        type=TYPE,
        sign_url=True,
        secure=True,
        cloud_name=_account()["cloud_name"],
        api_secret=_account()["api_secret"],
    )
    return url


def open_preview(file, byte_range=None):
    """The same, read by the server."""
    url = view_link(file)
    headers = {"Range": byte_range} if byte_range else {}
    return requests.get(url, headers=headers, stream=True, timeout=(5, 60))
