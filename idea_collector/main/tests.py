import json
import os
import tempfile
import time
from datetime import timedelta
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth.models import User
from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage, default_storage
from django.test import TestCase, override_settings

from idea_collector import storage_config

from .media_cleanup import cleanup_orphaned_media
from .models import Item, ItemFile
from .templatetags.main_extras import open_links_in_new_tab


class StorageConfigTests(TestCase):
    def test_get_media_root_falls_back_to_env_without_config_file(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            config_path = Path(tmp_dir) / "storage.json"
            with mock.patch.dict("os.environ", {"DJANGO_MEDIA_ROOT": "/tmp/media-fallback"}):
                self.assertEqual(
                    storage_config.get_media_root(config_path=config_path),
                    "/tmp/media-fallback",
                )

    def test_get_database_path_falls_back_to_env_without_config_file(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            config_path = Path(tmp_dir) / "storage.json"
            with mock.patch.dict("os.environ", {"DJANGO_DB_PATH": "/tmp/db-fallback.sqlite3"}):
                self.assertEqual(
                    storage_config.get_database_path(config_path=config_path),
                    "/tmp/db-fallback.sqlite3",
                )

    def test_get_paths_read_storage_json(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            config_path = Path(tmp_dir) / "storage.json"
            config_path.write_text(
                json.dumps(
                    {
                        "media_root": "/tmp/media-from-json",
                        "database_path": "/tmp/db-from-json.sqlite3",
                    }
                ),
                encoding="utf-8",
            )
            self.assertEqual(
                storage_config.get_media_root(config_path=config_path),
                "/tmp/media-from-json",
            )
            self.assertEqual(
                storage_config.get_database_path(config_path=config_path),
                "/tmp/db-from-json.sqlite3",
            )

    def test_save_media_root_preserves_database_path(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            config_path = Path(tmp_dir) / "storage.json"
            config_path.write_text(
                json.dumps({"database_path": "/tmp/db.sqlite3"}),
                encoding="utf-8",
            )
            storage_config.save_media_root("/tmp/new-media", config_path=config_path)
            config = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertEqual(config["media_root"], "/tmp/new-media")
            self.assertEqual(config["database_path"], "/tmp/db.sqlite3")

    def test_save_database_path_preserves_media_root(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            config_path = Path(tmp_dir) / "storage.json"
            config_path.write_text(
                json.dumps({"media_root": "/tmp/media"}),
                encoding="utf-8",
            )
            storage_config.save_database_path("/tmp/new.sqlite3", config_path=config_path)
            config = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertEqual(config["database_path"], "/tmp/new.sqlite3")
            self.assertEqual(config["media_root"], "/tmp/media")


    def test_get_or_create_secret_key_creates_file(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            config_path = Path(tmp_dir) / ".secret_key"
            self.assertFalse(config_path.exists())
            secret_key = storage_config.get_or_create_secret_key(config_path=config_path)
            self.assertTrue(config_path.exists())
            self.assertEqual(secret_key, config_path.read_text(encoding="utf-8").strip())
            self.assertGreaterEqual(len(secret_key), 50)

    def test_get_or_create_secret_key_reuses_existing_value(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            config_path = Path(tmp_dir) / ".secret_key"
            config_path.write_text("existing-key\n", encoding="utf-8")
            self.assertEqual(
                storage_config.get_or_create_secret_key(config_path=config_path),
                "existing-key",
            )

class MediaRootSettingsTests(TestCase):
    def setUp(self):
        self.original_media_root = str(settings.MEDIA_ROOT)
        self.original_storage = default_storage._wrapped

    def tearDown(self):
        settings.MEDIA_ROOT = self.original_media_root
        default_storage._wrapped = self.original_storage

    def test_settings_page_renders_media_root_field(self):
        response = self.client.get("/settings/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Media Root")

    def test_save_media_root_updates_path_and_storage(self):
        new_media_root = tempfile.mkdtemp()
        with mock.patch("idea_collector.storage_config.save_media_root") as save_mock:
            response = self.client.post(
                "/settings/",
                {
                    "media_root": new_media_root,
                    "save_storage": "",
                },
                follow=True,
            )
        save_mock.assert_called_once_with(os.path.abspath(new_media_root))
        self.assertEqual(str(settings.MEDIA_ROOT), os.path.abspath(new_media_root))
        self.assertEqual(str(default_storage.location), os.path.abspath(new_media_root))
        self.assertContains(response, f"Media root changed to {os.path.abspath(new_media_root)}")

    def test_save_media_root_creates_missing_directory(self):
        missing_media_root = str(Path(tempfile.mkdtemp()) / "does-not-exist-ideacollector-media")
        self.assertFalse(os.path.exists(missing_media_root))
        with mock.patch("idea_collector.storage_config.save_media_root") as save_mock:
            response = self.client.post(
                "/settings/",
                {
                    "media_root": missing_media_root,
                    "save_storage": "",
                },
                follow=True,
            )
        save_mock.assert_called_once_with(os.path.abspath(missing_media_root))
        self.assertTrue(os.path.isdir(missing_media_root))
        self.assertContains(response, "Media root changed to")

    def test_save_settings_does_not_touch_storage(self):
        original_media_root = str(settings.MEDIA_ROOT)
        with mock.patch("idea_collector.storage_config.save_media_root") as save_mock:
            response = self.client.post(
                "/settings/",
                {
                    "title": "Changed",
                    "primary_color": "#ff0000",
                    "media_root": "/tmp/ignored-media-root",
                    "database_path": "/tmp/ignored.sqlite3",
                    "save_settings": "",
                },
                follow=True,
            )
        save_mock.assert_not_called()
        self.assertEqual(str(settings.MEDIA_ROOT), original_media_root)
        self.assertContains(response, "Settings saved successfully!")

class DatabasePathSettingsTests(TestCase):
    def test_settings_page_renders_database_path_field(self):
        response = self.client.get("/settings/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Database Folder")

    def test_save_database_path_does_not_apply_before_restart(self):
        new_database_dir = tempfile.mkdtemp()
        original_database_path = str(settings.DATABASES["default"]["NAME"])
        expected_saved_path = os.path.abspath(
            os.path.join(new_database_dir, os.path.basename(original_database_path))
        )
        with mock.patch("idea_collector.storage_config.save_database_path") as save_mock, mock.patch(
            "main.views._copy_sqlite_database", return_value=False
        ):
            response = self.client.post(
                "/settings/",
                {
                    "media_root": str(settings.MEDIA_ROOT),
                    "database_path": new_database_dir,
                    "save_storage": "",
                },
                follow=True,
            )
        save_mock.assert_called_once_with(expected_saved_path)
        self.assertEqual(str(settings.DATABASES["default"]["NAME"]), original_database_path)
        self.assertContains(response, "Restart the app")


class LanAccessTests(TestCase):
    remote_addr = "203.0.113.9"

    def test_remote_anonymous_cannot_create_account(self):
        response = self.client.post(
            "/settings/",
            {
                "username": "remote-user",
                "password1": "a-strong-password-123",
                "password2": "a-strong-password-123",
                "create_account": "",
            },
            REMOTE_ADDR=self.remote_addr,
        )
        self.assertRedirects(response, "/settings/")
        self.assertFalse(User.objects.exists())

    def test_remote_anonymous_cannot_change_storage(self):
        new_media_root = tempfile.mkdtemp()
        with mock.patch(
            "idea_collector.storage_config.save_media_root"
        ) as media_mock, mock.patch(
            "idea_collector.storage_config.save_database_path"
        ) as database_mock:
            response = self.client.post(
                "/settings/",
                {
                    "media_root": new_media_root,
                    "database_path": str(Path(new_media_root) / "new.sqlite3"),
                    "save_storage": "",
                },
                REMOTE_ADDR=self.remote_addr,
            )
        self.assertRedirects(response, "/settings/")
        media_mock.assert_not_called()
        database_mock.assert_not_called()

    def test_remote_anonymous_settings_hide_admin_sections(self):
        response = self.client.get("/settings/", REMOTE_ADDR=self.remote_addr)
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Create Account")
        self.assertNotContains(response, "Save Storage")
        self.assertNotContains(response, "Media Root")
        self.assertContains(
            response, "Accounts can only be created on the host machine."
        )


class MediaServingTests(TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp_dir.cleanup)
        self.override = override_settings(MEDIA_ROOT=self.tmp_dir.name)
        self.override.enable()
        self.addCleanup(self.override.disable)

    def test_media_is_served_when_debug_is_disabled(self):
        self.assertFalse(settings.DEBUG)
        probe = Path(self.tmp_dir.name) / "probe.txt"
        probe.write_text("ok", encoding="utf-8")
        response = self.client.get(f"{settings.MEDIA_URL}probe.txt")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(b"".join(response.streaming_content), b"ok")


class PathBrowserTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("path-browser", password="test-pass-123")
        self.client.force_login(self.user)

    def test_lists_directories(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            (Path(tmp_dir) / "media-folder").mkdir()
            response = self.client.get("/settings/browse/", {"path": tmp_dir})
            self.assertEqual(response.status_code, 200)
            data = response.json()
            self.assertEqual(Path(data["path"]), Path(tmp_dir))
            names = [entry["name"] for entry in data["directories"]]
            self.assertIn("media-folder", names)

    def test_lists_sqlite_files_when_requested(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            (Path(tmp_dir) / "data.sqlite3").write_text("", encoding="utf-8")
            (Path(tmp_dir) / "notes.txt").write_text("", encoding="utf-8")
            response = self.client.get("/settings/browse/", {"path": tmp_dir, "files": "1"})
            self.assertEqual(response.status_code, 200)
            names = [entry["name"] for entry in response.json()["files"]]
            self.assertIn("data.sqlite3", names)
            self.assertNotIn("notes.txt", names)

    def test_anonymous_remote_request_is_forbidden(self):
        self.client.logout()
        User.objects.all().delete()
        response = self.client.get("/settings/browse/", REMOTE_ADDR="203.0.113.9")
        self.assertEqual(response.status_code, 403)

    def test_anonymous_local_request_may_browse(self):
        self.client.logout()
        User.objects.all().delete()
        response = self.client.get("/settings/browse/", REMOTE_ADDR="127.0.0.1")
        self.assertEqual(response.status_code, 200)

    def test_authenticated_user_may_browse(self):
        response = self.client.get("/settings/browse/", REMOTE_ADDR="203.0.113.9")
        self.assertEqual(response.status_code, 200)


class ItemDetailTimestampTests(TestCase):
    def test_shows_created_and_updated(self):
        item = Item.objects.create(name="Timestamp item", description="")
        Item.objects.filter(pk=item.pk).update(
            updated_at=item.created_at + timedelta(hours=2)
        )
        response = self.client.get(f"/items/{item.pk}/")
        self.assertContains(response, "Created on")
        self.assertContains(response, "Updated on")

    def test_hides_updated_when_never_edited(self):
        item = Item.objects.create(name="Fresh item", description="")
        response = self.client.get(f"/items/{item.pk}/")
        self.assertContains(response, "Created on")
        self.assertNotContains(response, "Updated on")

    def test_hides_updated_when_difference_is_below_display_precision(self):
        item = Item.objects.create(name="Fresh item", description="")
        Item.objects.filter(pk=item.pk).update(
            updated_at=item.created_at + timedelta(microseconds=1)
        )
        response = self.client.get(f"/items/{item.pk}/")
        self.assertContains(response, "Created on")
        self.assertNotContains(response, "Updated on")


class MediaCleanupTests(TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp_dir.cleanup)
        self.override = override_settings(MEDIA_ROOT=self.tmp_dir.name)
        self.override.enable()
        self.addCleanup(self.override.disable)

        self.media_root = Path(self.tmp_dir.name)
        (self.media_root / "content" / "ckeditor").mkdir(parents=True)

        self.used_image = self.media_root / "content" / "ckeditor" / "used.png"
        self.used_image.write_bytes(b"used")
        self.orphan_image = self.media_root / "content" / "ckeditor" / "orphan.png"
        self.orphan_image.write_bytes(b"orphan-file-content")

        self.item = Item.objects.create(
            name="Referencing item",
            description='<p><img src="/media/content/ckeditor/used.png"></p>',
        )
        self.item_file = ItemFile.objects.create(
            item=self.item,
            file=ContentFile(b"pdf", name="doc.pdf"),
        )
        self.attached_file = self.media_root / self.item_file.file.name
        for path in (self.used_image, self.orphan_image, self.attached_file):
            os.utime(path, (time.time() - 48 * 3600,) * 2)

    def test_deletes_only_unreferenced_files(self):
        deleted, kept, freed_bytes = cleanup_orphaned_media()
        self.assertEqual([os.path.join("content", "ckeditor", "orphan.png")], [d for d in deleted])
        self.assertEqual(2, kept)
        self.assertGreater(freed_bytes, 0)
        self.assertTrue(self.used_image.exists())
        self.assertTrue(self.attached_file.exists())
        self.assertFalse(self.orphan_image.exists())

    def test_keeps_files_inside_grace_period(self):
        os.utime(self.orphan_image, (time.time(), time.time()))
        deleted, kept, _ = cleanup_orphaned_media()
        self.assertEqual([], deleted)
        self.assertEqual(3, kept)
        self.assertTrue(self.orphan_image.exists())

    def test_settings_post_cleanup_removes_orphans(self):
        response = self.client.post("/settings/", {"cleanup_media": ""}, follow=True)
        self.assertContains(response, "Removed 1 unused media file")
        self.assertFalse(self.orphan_image.exists())
        self.assertTrue(self.used_image.exists())

    def test_never_touches_files_outside_managed_folders(self):
        (self.media_root / "backups").mkdir()
        outside = self.media_root / "backups" / "police.pdf"
        outside.write_bytes(b"important")
        loose = self.media_root / "holiday.jpg"
        loose.write_bytes(b"photo")
        old = time.time() - 48 * 3600
        os.utime(outside, (old, old))
        os.utime(loose, (old, old))

        deleted, kept, _ = cleanup_orphaned_media()
        self.assertEqual([os.path.join("content", "ckeditor", "orphan.png")], deleted)
        self.assertTrue(outside.exists())
        self.assertTrue(loose.exists())
        self.assertTrue((self.media_root / "backups").exists())

    def test_remote_anonymous_cannot_trigger_cleanup(self):
        response = self.client.post(
            "/settings/", {"cleanup_media": ""}, REMOTE_ADDR="203.0.113.9"
        )
        self.assertRedirects(response, "/settings/")
        self.assertTrue(self.orphan_image.exists())


class OpenLinksInNewTabTests(TestCase):
    def test_adds_target_and_rel_to_plain_link(self):
        result = open_links_in_new_tab('<a href="https://youtube.com/watch?v=x">yt</a>')
        self.assertIn('target="_blank"', result)
        self.assertIn('rel="noopener noreferrer"', result)

    def test_leaves_existing_target_untouched(self):
        original = '<a href="https://a.de" target="_self">x</a>'
        self.assertEqual(open_links_in_new_tab(original), original)

    def test_keeps_existing_rel_and_only_adds_target(self):
        result = open_links_in_new_tab('<a href="https://a.de" rel="me">x</a>')
        self.assertIn('target="_blank"', result)
        self.assertIn('rel="me"', result)
        self.assertNotIn("noopener", result)

    def test_does_not_match_non_anchor_tags(self):
        original = "<abbr title='h'>h</abbr>"
        self.assertEqual(open_links_in_new_tab(original), original)

    def test_anchor_without_href_is_left_unchanged(self):
        original = '<a name="top">x</a>'
        self.assertEqual(open_links_in_new_tab(original), original)

    def test_empty_value_returned_unchanged(self):
        self.assertEqual(open_links_in_new_tab(""), "")
        self.assertIsNone(open_links_in_new_tab(None))
