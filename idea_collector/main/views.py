import ipaddress
import json
import os
import shutil
import sqlite3
import string

from django.conf import settings
from django.shortcuts import get_object_or_404, redirect, render
from django.contrib import messages
from django.contrib.auth import login, logout as auth_logout
from django.contrib.auth.models import User
from django.forms import modelform_factory
from django.http import JsonResponse
from django.db import models
from idea_collector import storage_config
from .media_cleanup import cleanup_orphaned_media
from .forms import (
    CustomFilterForm,
    DatabasePathForm,
    ItemForm,
    MediaRootForm,
    StyledUserCreationForm,
    TagForm,
)
from .models import (
    CustomFilter,
    Item,
    ItemAudio,
    ItemFile,
    ItemVideo,
    SiteSettings,
    Tag,
    UserFilterPreference,
)

EXTRA_FILTER_KEYS = ("color", "media")
SORT_ORDER_VALUES = {value for value, _ in UserFilterPreference.SORT_CHOICES}
SQLITE_EXTENSIONS = (".sqlite3", ".sqlite", ".db")
MAX_BROWSE_ENTRIES = 500

SiteSettingsForm = modelform_factory(
    SiteSettings, fields=['title', 'primary_color']
)

def _copy_directory_contents(source, destination):
    copied = 0
    for root, _, files in os.walk(source):
        rel_root = os.path.relpath(root, source)
        target_root = destination if rel_root == "." else os.path.join(destination, rel_root)
        os.makedirs(target_root, exist_ok=True)
        for name in files:
            src_file = os.path.join(root, name)
            dst_file = os.path.join(target_root, name)
            if not os.path.exists(dst_file):
                shutil.copy2(src_file, dst_file)
                copied += 1
    return copied


def save_media_root_from_post(request):
    media_root_form = MediaRootForm(request.POST)
    if not media_root_form.is_valid():
        for error in media_root_form.errors.get("media_root", []):
            messages.error(request, f"Media root: {error}")
        return media_root_form
    new_media_root = os.path.abspath(media_root_form.cleaned_data["media_root"])
    previous_media_root = os.path.abspath(str(settings.MEDIA_ROOT))

    if new_media_root == previous_media_root:
        messages.info(request, "Media root is unchanged.")
        return media_root_form

    if os.path.isdir(previous_media_root) and os.path.commonpath([previous_media_root, new_media_root]) == previous_media_root:
        messages.error(request, "The new media root must not be inside the current media root.")
        return media_root_form

    copied = 0
    try:
        os.makedirs(new_media_root, exist_ok=True)
        if os.path.isdir(previous_media_root):
            copied = _copy_directory_contents(previous_media_root, new_media_root)
        storage_config.apply_media_root(new_media_root)
    except OSError as exc:
        messages.error(request, f"Could not change media root: {exc}")
        return media_root_form

    messages.success(request, f"Media root changed to {new_media_root}.")
    if os.path.isdir(previous_media_root):
        messages.info(request, f"Copied {copied} existing media file(s) to the new folder.")
    else:
        messages.info(request, "No existing media folder was found to copy.")
    messages.info(request, "A restart of the app is recommended so all components use the new media path.")
    return media_root_form


def _copy_sqlite_database(source, destination):
    os.makedirs(os.path.dirname(destination) or ".", exist_ok=True)
    if not os.path.exists(source):
        return False
    src_conn = sqlite3.connect(source)
    try:
        dst_conn = sqlite3.connect(destination)
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
    finally:
        src_conn.close()
    for suffix in ("-wal", "-shm"):
        sidecar = source + suffix
        if os.path.exists(sidecar):
            shutil.copy2(sidecar, destination + suffix)
    return True


def save_database_path_from_post(request):
    database_path_form = DatabasePathForm(request.POST)
    if not database_path_form.is_valid():
        for error in database_path_form.errors.get("database_path", []):
            messages.error(request, f"Database path: {error}")
        return database_path_form
    new_database_path = os.path.abspath(database_path_form.cleaned_data["database_path"])
    current_database_path = os.path.abspath(str(settings.DATABASES["default"]["NAME"]))

    if new_database_path == current_database_path:
        messages.info(request, "Database path is unchanged.")
        return database_path_form

    try:
        copied = _copy_sqlite_database(current_database_path, new_database_path)
        storage_config.save_database_path(new_database_path)
    except (OSError, sqlite3.Error) as exc:
        messages.error(request, f"Could not change database path: {exc}")
        return database_path_form

    messages.success(request, f"Database path saved as {new_database_path}. Restart the app to use it.")
    if copied:
        messages.info(request, "The current database was copied to the selected folder so your data stays available after restart.")
    else:
        messages.warning(request, "The current database file could not be found to copy. Run migrations after restart if needed.")
    return database_path_form



def _format_size(num_bytes):
    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024:
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def _is_local_request(request):
    try:
        return ipaddress.ip_address(request.META.get("REMOTE_ADDR", "")).is_loopback
    except ValueError:
        return False


def _can_browse(request):
    return request.user.is_authenticated or _is_local_request(request)


def _list_drives():
    if os.name == "nt":
        return [f"{letter}:\\" for letter in string.ascii_uppercase if os.path.exists(f"{letter}:\\")]
    return ["/"]


def browse_directories(request):
    if not _can_browse(request):
        return JsonResponse(
            {"error": "Browsing is only available for signed-in users."}, status=403
        )

    include_files = request.GET.get("files") == "1"
    requested = request.GET.get("path", "").strip()

    if requested:
        current = os.path.abspath(requested)
        if os.path.isfile(current):
            current = os.path.dirname(current)
    else:
        current = os.path.expanduser("~")

    if not os.path.isdir(current):
        current = os.path.expanduser("~")

    directories = []
    files = []
    try:
        with os.scandir(current) as entries:
            for entry in entries:
                try:
                    if entry.is_dir():
                        directories.append({"name": entry.name, "path": entry.path})
                    elif include_files and entry.name.lower().endswith(SQLITE_EXTENSIONS):
                        files.append({"name": entry.name, "path": entry.path})
                except OSError:
                    continue
    except OSError:
        return JsonResponse({"error": f"Cannot read directory {current}."}, status=400)

    directories.sort(key=lambda item: item["name"].lower())
    files.sort(key=lambda item: item["name"].lower())
    parent = os.path.dirname(current)

    return JsonResponse(
        {
            "path": current,
            "parent": "" if parent == current else parent,
            "drives": _list_drives(),
            "directories": directories[:MAX_BROWSE_ENTRIES],
            "files": files[:MAX_BROWSE_ENTRIES],
        }
    )


def settings_view(request):
    settings_obj = SiteSettings.get_solo()
    
    tags = Tag.objects.all()

    settings_form = SiteSettingsForm(instance=settings_obj)
    tag_form = TagForm()
    custom_filter_form = CustomFilterForm()
    media_root_form = MediaRootForm(initial={"media_root": settings.MEDIA_ROOT})
    database_path_form = DatabasePathForm(initial={"database_path": os.path.dirname(str(settings.DATABASES['default']['NAME']))})

    is_local_request = _is_local_request(request)
    can_register = not User.objects.exists() and is_local_request
    can_manage_storage = request.user.is_authenticated or is_local_request
    registration_form = None

    if not request.user.is_authenticated and can_register:
        registration_form = StyledUserCreationForm()

    if request.method == 'POST':
        if 'save_settings' in request.POST:
            settings_form = SiteSettingsForm(request.POST, instance=settings_obj)
            if settings_form.is_valid():
                settings_form.save()
                messages.success(request, 'Settings saved successfully!')
                return redirect('settings')

        elif 'save_storage' in request.POST:
            if not can_manage_storage:
                messages.warning(
                    request,
                    'Storage settings can only be changed on the host machine or while signed in.',
                )
                return redirect('settings')
            media_root_form = save_media_root_from_post(request) or MediaRootForm(request.POST)
            database_path_form = save_database_path_from_post(request) or DatabasePathForm(request.POST)
            if not media_root_form.errors and not database_path_form.errors:
                return redirect('settings')

        elif 'cleanup_media' in request.POST:
            if not can_manage_storage:
                messages.warning(
                    request,
                    'Media cleanup can only be run on the host machine or while signed in.',
                )
                return redirect('settings')
            deleted, kept, freed_bytes = cleanup_orphaned_media()
            if deleted:
                messages.success(
                    request,
                    f"Removed {len(deleted)} unused media file(s) and freed {_format_size(freed_bytes)}.",
                )
            else:
                messages.info(request, "No unused media files found.")
            return redirect('settings')

        elif 'create_account' in request.POST and not request.user.is_authenticated:
            if not can_register:
                messages.warning(
                    request, 'Accounts can only be created on the host machine.'
                )
                return redirect('settings')
            registration_form = StyledUserCreationForm(request.POST)
            if registration_form.is_valid():
                user = registration_form.save()
                login(
                    request,
                    user,
                    backend="django.contrib.auth.backends.ModelBackend",
                )
                messages.success(
                    request, 'Account created. You are now signed in.'
                )
                return redirect('settings')

        elif 'delete_account' in request.POST and request.user.is_authenticated:
            user = request.user
            auth_logout(request)
            user.delete()
            messages.success(
                request, 'Account deleted. The app is now accessible without login.'
            )
            return redirect('settings')

        elif 'save_tag' in request.POST:
            tag_id = request.POST.get('tag_id')
            if tag_id:
                tag_instance = get_object_or_404(Tag, pk=tag_id)
                tag_form = TagForm(request.POST, instance=tag_instance)
            else:       
                tag_form = TagForm(request.POST)

            if tag_form.is_valid():
                tag_form.save()
                messages.success(request, 'Tag saved successfully!')
                return redirect('settings')

        elif 'delete_tag' in request.POST:
            tag_id = request.POST.get('tag_id')
            tag_instance = get_object_or_404(Tag, pk=tag_id)
            tag_instance.delete()
            messages.success(request, 'Tag deleted successfully!')
            return redirect('settings')

        elif 'save_custom_filter' in request.POST:
            custom_filter_id = request.POST.get('custom_filter_id')
            if custom_filter_id:
                custom_filter_instance = get_object_or_404(
                    CustomFilter, pk=custom_filter_id
                )
                custom_filter_form = CustomFilterForm(
                    request.POST, instance=custom_filter_instance
                )
            else:
                custom_filter_form = CustomFilterForm(request.POST)

            if custom_filter_form.is_valid():
                custom_filter = custom_filter_form.save(commit=False)
                custom_filter.save()
                custom_filter_form.save_m2m()
                messages.success(request, 'Custom filter saved successfully!')
                return redirect('settings')

        elif 'delete_custom_filter' in request.POST:
            custom_filter = get_object_or_404(
                CustomFilter,
                pk=request.POST.get('custom_filter_id'),
            )
            custom_filter.delete()
            messages.success(request, 'Custom filter deleted successfully!')
            return redirect('settings')

    custom_filters = list(
        CustomFilter.objects.all().prefetch_related("items")
    )
    for custom_filter in custom_filters:
        custom_filter.item_ids = [item.pk for item in custom_filter.items.all()]

    context = {
        'form': settings_form,    
        'tag_form': tag_form,      
        'custom_filter_form': custom_filter_form,
        'media_root_form': media_root_form,
        'media_root': settings.MEDIA_ROOT,
        'database_path_form': database_path_form,
        'database_path': settings.DATABASES['default']['NAME'],
        'custom_filters': custom_filters,
        'tags': tags,               
        'registration_form': registration_form,
        'can_register': can_register,
        'can_manage_storage': can_manage_storage,
    }
    return render(request, 'main/settings.html', context)


def logout_view(request):
    if request.method != 'POST':
        return redirect('items')
    auth_logout(request)
    return redirect('login')


def items(request):
    pinned_items = Item.objects.filter(pinned=True).prefetch_related(
        "tags", "videos", "audios", "files", "referenced_items", "custom_filters"
    ).order_by("pin_order", "name")
    unpinned_items = Item.objects.filter(pinned=False).prefetch_related(
        "tags", "videos", "audios", "files", "referenced_items", "custom_filters"
    ).order_by("name")

    visible_filters = []
    sort_order = "name_asc"
    preference = UserFilterPreference.objects.first()
    if preference:
        visible_filters = [
            key for key in preference.visible_filters
            if key in EXTRA_FILTER_KEYS
        ]
        if preference.sort_order in SORT_ORDER_VALUES:
            sort_order = preference.sort_order

    return render(
        request,
        "main/items.html",
        {
            "active": "items",
            "pinned_items": pinned_items,
            "unpinned_items": unpinned_items,
            "tags": Tag.objects.all(),
            "color_choices": Item.COLOR_CHOICES,
            "sort_choices": UserFilterPreference.SORT_CHOICES,
            "custom_filters": CustomFilter.objects.all(),
            "visible_filters": visible_filters,
            "sort_order": sort_order,
            "filter_prefs_in_db": True,
        },
    )


def filter_preferences(request):
    if request.method != "POST":
        return JsonResponse({"ok": False}, status=405)

    try:
        data = json.loads(request.body or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"ok": False}, status=400)

    visible_filters = data.get("visible_filters", [])
    if not isinstance(visible_filters, list):
        return JsonResponse({"ok": False}, status=400)

    visible_filters = [
        key for key in visible_filters if key in EXTRA_FILTER_KEYS
    ]

    sort_order = data.get("sort_order", "name_asc")
    if sort_order not in SORT_ORDER_VALUES:
        sort_order = "name_asc"

    preference, _ = UserFilterPreference.objects.get_or_create(pk=1)
    preference.visible_filters = visible_filters
    preference.sort_order = sort_order
    preference.save(update_fields=["visible_filters", "sort_order"])
    return JsonResponse({"ok": True})


def item_toggle_pin(request, pk):
    item = get_object_or_404(Item, pk=pk)
    if not item.pinned:
        max_order = Item.objects.filter(pinned=True).aggregate(
            models.Max("pin_order")
        )["pin_order__max"]
        item.pin_order = (max_order or 0) + 1
        item.pinned = True
    else:
        item.pinned = False
        item.pin_order = None
    item.save(update_fields=["pinned", "pin_order"])
    return JsonResponse({"pinned": item.pinned})


def item_reorder(request):
    if request.method != "POST":
        return JsonResponse({"ok": False}, status=405)
    order = request.POST.getlist("order")
    for index, pk in enumerate(order, start=1):
        Item.objects.filter(pk=pk, pinned=True).update(pin_order=index)
    return JsonResponse({"ok": True})


def item_detail(request, pk):
    item = get_object_or_404(
        Item.objects.prefetch_related("tags", "videos", "audios", "files", "referenced_items", "referenced_items__tags"),
        pk=pk,
    )
    context = {
        "active": "items",
        "item": item,
    }
    return render(request, "main/item_detail.html", context)


def _save_media(item, request):
    for f in request.FILES.getlist("videos"):
        ItemVideo.objects.create(item=item, video=f)
    for f in request.FILES.getlist("audios"):
        ItemAudio.objects.create(item=item, audio=f)
    for f in request.FILES.getlist("files"):
        ItemFile.objects.create(item=item, file=f)


def _delete_media(model, field, item, pks):
    for media in model.objects.filter(item=item, pk__in=pks):
        getattr(media, field).delete(save=False)
        media.delete()


def _delete_media_selection(item, request):
    _delete_media(ItemVideo, "video", item, request.POST.getlist("delete_videos"))
    _delete_media(ItemAudio, "audio", item, request.POST.getlist("delete_audios"))
    _delete_media(ItemFile, "file", item, request.POST.getlist("delete_files"))


def item_create(request):
    if request.method == "POST":
        form = ItemForm(request.POST)
        if form.is_valid():
            item = form.save()

            _save_media(item, request)

            return redirect("item_detail", pk=item.pk)
    else:
        form = ItemForm()

    return render(request, "main/item_form.html", {"form": form, "active": "items"})


def item_update(request, pk):
    item = get_object_or_404(Item, pk=pk)

    if request.method == "POST":
        form = ItemForm(request.POST, instance=item)
        if form.is_valid():
            item = form.save()
            _delete_media_selection(item, request)
            _save_media(item, request)

            return redirect("item_detail", pk=item.pk)
    else:
        form = ItemForm(instance=item)

    return render(
        request,
        "main/item_form.html",
        {"form": form, "item": item, "active": "items"},
    )


def item_delete(request, pk):
    item = get_object_or_404(Item, pk=pk)

    if request.method != "POST":
        return redirect("item_detail", pk=item.pk)

    for video in item.videos.all():
        video.video.delete(save=False)
    for audio in item.audios.all():
        audio.audio.delete(save=False)
    for file in item.files.all():
        file.file.delete(save=False)
    item.delete()

    return redirect("items")