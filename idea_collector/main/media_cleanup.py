import html
import os
import re
import time
from urllib.parse import unquote

from django.conf import settings

from .models import Item, ItemAudio, ItemFile, ItemVideo

SRC_HREF_RE = re.compile(r'(?:src|href)\s*=\s*["\']([^"\']*)["\']', re.IGNORECASE)
GRACE_SECONDS = 24 * 60 * 60

MEDIA_FIELD_SOURCES = (
    (ItemVideo, "video"),
    (ItemAudio, "audio"),
    (ItemFile, "file"),
)

# Only files inside these folders (relative to MEDIA_ROOT) may ever be removed.
# They match the upload targets of CKEditor and the Item media FileFields.
CLEANUP_PREFIXES = (
    "content/ckeditor",
    "items/videos",
    "items/audios",
    "items/files",
)


def _is_cleanable(relative):
    normalized = os.path.normcase(relative).replace("\\", "/")
    return any(
        normalized == prefix or normalized.startswith(prefix + "/")
        for prefix in CLEANUP_PREFIXES
    )


def _media_relative_path(url):
    url = html.unescape(url).split("#", 1)[0].split("?", 1)[0]
    url = unquote(url).replace("\\", "/")
    media_url = settings.MEDIA_URL
    index = url.find(media_url)
    if index == -1:
        return None
    return url[index + len(media_url):].lstrip("/")


def collect_referenced_paths():
    referenced = set()
    for description in Item.objects.values_list("description", flat=True):
        for url in SRC_HREF_RE.findall(description or ""):
            relative = _media_relative_path(url)
            if relative:
                referenced.add(os.path.normpath(relative))
    for model, field in MEDIA_FIELD_SOURCES:
        for name in model.objects.exclude(**{field: ""}).values_list(field, flat=True):
            if name:
                referenced.add(os.path.normpath(name))
    return {os.path.normcase(path) for path in referenced}


def _remove_empty_directories(media_root):
    for prefix in CLEANUP_PREFIXES:
        top = os.path.join(media_root, *prefix.split("/"))
        if not os.path.isdir(top):
            continue
        for root, dirs, _ in os.walk(top, topdown=False):
            for name in dirs:
                try:
                    os.rmdir(os.path.join(root, name))
                except OSError:
                    pass


def cleanup_orphaned_media(grace_seconds=GRACE_SECONDS):
    media_root = os.path.abspath(str(settings.MEDIA_ROOT))
    if not os.path.isdir(media_root):
        return [], 0, 0
    if os.path.dirname(media_root) == media_root:
        return [], 0, 0

    referenced = collect_referenced_paths()
    cutoff = time.time() - grace_seconds
    deleted = []
    kept = 0
    freed_bytes = 0

    for root, _, files in os.walk(media_root):
        for name in files:
            full_path = os.path.join(root, name)
            relative = os.path.relpath(full_path, media_root)
            if not _is_cleanable(relative):
                kept += 1
                continue
            if os.path.normcase(os.path.normpath(relative)) in referenced:
                kept += 1
                continue
            try:
                stat = os.stat(full_path)
                if stat.st_mtime > cutoff:
                    kept += 1
                    continue
                os.remove(full_path)
            except OSError:
                continue
            deleted.append(relative)
            freed_bytes += stat.st_size

    _remove_empty_directories(media_root)
    return deleted, kept, freed_bytes
