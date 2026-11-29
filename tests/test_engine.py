#!/usr/bin/python3
"""Tests for the engine. They run in a throwaway home folder and never touch real files or iCloud.

    /usr/bin/python3 tests/test_engine.py

iCloud itself is replaced by a stub: the tests decide which files count as uploaded.
"""
import importlib.util
import json
import os
import shutil
import string
import subprocess
import sys
import tempfile
import time
import unittest

ENGINE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "engine", "icloud-offload.py")
DAY = 86400


def write(path, size=0, age_days=0):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(b"x" * size)
    if age_days:
        t = time.time() - age_days * DAY
        os.utime(path, (t, t))
    return path


class EngineCase(unittest.TestCase):
    def setUp(self):
        self.home = os.path.realpath(tempfile.mkdtemp(prefix="freespace-test-"))
        self.old_home = os.environ.get("HOME")
        os.environ["HOME"] = self.home
        os.makedirs(os.path.join(self.home, "Library", "Mobile Documents", "com~apple~CloudDocs"))
        self.projects = os.path.join(self.home, "Projects")
        os.makedirs(self.projects)

    def tearDown(self):
        if self.old_home is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = self.old_home
        for dirpath, dirnames, _ in os.walk(self.home):   # tests create read-only folders on purpose
            for d in dirnames:
                full = os.path.join(dirpath, d)
                if not os.path.islink(full):
                    os.chmod(full, 0o700)
        shutil.rmtree(self.home, ignore_errors=True)

    def engine(self, folders=("~/Projects",), **settings):
        """Load a fresh copy of the engine that sees the test home and the given settings."""
        state = os.path.join(self.home, "Library", "Application Support", "icloud-offload")
        os.makedirs(state, exist_ok=True)
        cfg = dict({"folders": list(folders), "min_size_mb": 1, "idle_days": 5, "session_days": 14}, **settings)
        with open(os.path.join(state, "config.json"), "w") as f:
            json.dump(cfg, f)
        spec = importlib.util.spec_from_file_location("engine_under_test", ENGINE)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        mod.QUIET = True
        mod.uploaded = set()   # the stub's idea of what iCloud has

        def fake_tool(cmd, paths):
            if cmd == "status":
                return [["true", "true" if p in mod.uploaded else "false", "false", "", "", p] for p in paths]
            return [["evicted", p] if p in mod.uploaded else ["not-uploaded", p] for p in paths]

        mod.run_tool = fake_tool
        return mod


class Offload(EngineCase):
    def test_moves_only_big_idle_media_and_leaves_a_link(self):
        big_idle = write(os.path.join(self.projects, "film", "cut", "final.mov"), 2_000_000, age_days=10)
        fresh = write(os.path.join(self.projects, "film", "today.mov"), 2_000_000)
        small = write(os.path.join(self.projects, "film", "tiny.mov"), 10_000, age_days=10)
        code = write(os.path.join(self.projects, "film", "dump.json"), 2_000_000, age_days=10)
        dep = write(os.path.join(self.projects, "web", "node_modules", "pkg", "demo.mp4"), 2_000_000, age_days=10)
        e = self.engine()
        result = e.offload()
        self.assertEqual((result["moved"], result["bytes"]), (1, 2_000_000))
        dest = os.path.join(e.OFFLOAD, "Projects", "film", "cut", "final.mov")
        self.assertTrue(os.path.islink(big_idle))
        self.assertEqual(os.readlink(big_idle), dest)
        self.assertEqual(os.path.getsize(big_idle), 2_000_000)   # readable through the link
        for untouched in (fresh, small, code, dep):
            self.assertFalse(os.path.islink(untouched), untouched)
        self.assertEqual([x["orig"] for x in e.manifest_entries()], [big_idle])

    def test_second_run_moves_nothing(self):
        write(os.path.join(self.projects, "a.zip"), 2_000_000, age_days=10)
        self.engine().offload()
        self.assertEqual(self.engine().offload()["moved"], 0)

    def test_restore_brings_the_file_back(self):
        path = write(os.path.join(self.projects, "audio", "take.wav"), 1_500_000, age_days=10)
        e = self.engine()
        e.offload()
        dest = os.readlink(path)
        e.restore(path)
        self.assertFalse(os.path.islink(path))
        self.assertEqual(os.path.getsize(path), 1_500_000)
        self.assertFalse(os.path.exists(dest))
        self.assertEqual(self.engine().scan_candidates(), [])   # fresh access time: not moved again

    def test_files_tracked_by_git_stay(self):
        repo = os.path.join(self.projects, "site")
        tracked = write(os.path.join(repo, "assets", "intro.mp4"), 2_000_000, age_days=10)
        loose = write(os.path.join(repo, "exports", "render.mp4"), 2_000_000, age_days=10)
        env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
                   GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")
        for cmd in (["init", "-q"], ["add", "assets/intro.mp4"], ["commit", "-q", "-m", "add"]):
            subprocess.run(["git", "-C", repo] + cmd, check=True, env=env, capture_output=True)
        t = time.time() - 10 * DAY
        os.utime(tracked, (t, t))
        self.engine().offload()
        self.assertFalse(os.path.islink(tracked))
        self.assertTrue(os.path.islink(loose))

    def test_folders_with_the_same_name_get_separate_places(self):
        a = os.path.join(self.home, "work", "Media")
        b = os.path.join(self.home, "home", "Media")
        fa = write(os.path.join(a, "one.mov"), 2_000_000, age_days=10)
        fb = write(os.path.join(b, "one.mov"), 2_000_000, age_days=10)
        e = self.engine(folders=("~/work/Media", "~/home/Media"))
        self.assertEqual(e.offload()["moved"], 2)
        self.assertEqual(os.readlink(fa), os.path.join(e.OFFLOAD, "Media", "one.mov"))
        self.assertEqual(os.readlink(fb), os.path.join(e.OFFLOAD, "Media-2", "one.mov"))


class Evict(EngineCase):
    def test_only_uploaded_copies_are_removed(self):
        up = write(os.path.join(self.projects, "up.mov"), 2_000_000, age_days=10)
        waiting = write(os.path.join(self.projects, "waiting.mov"), 2_000_000, age_days=10)
        e = self.engine()
        e.offload()
        e.uploaded = {os.readlink(up)}
        result = e.evict()
        self.assertEqual((result["files"], result["freed"], result["waiting"]), (1, 2_000_000, 1))
        self.assertTrue(os.path.islink(waiting))

    def test_daily_pass_keeps_recently_used_copies_but_the_button_does_not(self):
        path = write(os.path.join(self.projects, "clip.mov"), 2_000_000, age_days=10)
        e = self.engine()
        e.offload()
        dest = os.readlink(path)
        os.utime(dest, None)          # somebody opened it just now
        e.uploaded = {dest}
        self.assertEqual(e.evict()["files"], 0)
        self.assertEqual(e.evict(manual=True)["files"], 1)


class NowAndLater(EngineCase):
    """macOS keeps the data of an evicted copy as a cache it drops only when space is needed, so the
    app must not promise that space "right away" or report it as freed."""

    def test_scan_counts_copies_as_later_and_archive_sources_as_now(self):
        clip = write(os.path.join(self.projects, "clip.mov"), 2_000_000, age_days=10)
        src = os.path.join(self.home, "old-project")
        write(os.path.join(src, "notes.txt"), 300_000)
        e = self.engine()
        e.offload()
        rec = e.make_archive([src], self.home, "old-project", gz=False, auto_delete=True, label="old-project")
        e.uploaded = {os.readlink(clip), rec["tar"]}
        rows = {c["id"]: c for c in e.scan_data()["categories"]}
        row = rows["evict"]
        self.assertEqual(row["later_bytes"], 2_000_000 + os.path.getsize(rec["tar"]))   # the two local copies
        self.assertGreaterEqual(row["bytes"] - row["later_bytes"], 300_000)             # the archive source

    def test_rows_never_promise_more_now_than_they_hold(self):
        rows = {c["id"]: c for c in self.engine().demo_data()["categories"]}
        for cid, c in rows.items():
            self.assertTrue(0 <= c["later_bytes"] <= (c["bytes"] or 0), cid)
        self.assertEqual(rows["offload"]["later_bytes"], rows["offload"]["bytes"])
        self.assertEqual(rows["sessions"]["later_bytes"], rows["sessions"]["bytes"])
        self.assertEqual(rows["app-caches"]["later_bytes"], 0)
        self.assertTrue(0 < rows["evict"]["later_bytes"] < rows["evict"]["bytes"])

    def test_button_reports_evicted_copies_as_a_note(self):
        clip = write(os.path.join(self.projects, "clip.mov"), 2_000_000, age_days=10)
        e = self.engine()
        e.offload()
        e.uploaded = {os.readlink(clip)}
        note = e.apply_evict(None)
        self.assertIsInstance(note, str)
        self.assertIn("2 MB", note)


class Archives(EngineCase):
    def make_source(self):
        src = os.path.join(self.home, "old-project")
        write(os.path.join(src, "notes.txt"), 300)
        write(os.path.join(src, "data", "table.csv"), 5_000)
        write(os.path.join(src, "node_modules", "pkg", "index.js"), 9_000)
        return src

    def test_archive_is_checked_and_skips_rebuildable_folders(self):
        src = self.make_source()
        e = self.engine()
        rec = e.make_archive([src], self.home, "old-project", gz=True, auto_delete=True, label="old-project")
        self.assertTrue(rec["verified"])
        self.assertEqual(sorted(rec["files"]), ["old-project/data/table.csv", "old-project/notes.txt"])
        self.assertTrue(os.path.isfile(rec["tar"]))

    def test_source_is_removed_only_after_the_upload(self):
        src = self.make_source()
        e = self.engine()
        rec = e.make_archive([src], self.home, "old-project", gz=False, auto_delete=True, label="old-project")
        self.assertEqual(e.finalize(all_archives=False)["removed"], 0)
        self.assertTrue(os.path.isdir(src))
        e.uploaded = {rec["tar"]}
        self.assertEqual(e.finalize(all_archives=False)["removed"], 1)
        self.assertFalse(os.path.exists(src))
        self.assertTrue(os.path.isfile(rec["tar"]))

    def test_changed_source_is_kept(self):
        src = self.make_source()
        e = self.engine()
        rec = e.make_archive([src], self.home, "old-project", gz=False, auto_delete=True, label="old-project")
        write(os.path.join(src, "notes.txt"), 999)   # edited after packing
        e.uploaded = {rec["tar"]}
        self.assertEqual(e.finalize(all_archives=False)["removed"], 0)
        self.assertTrue(os.path.isdir(src))

    def test_read_only_folders_inside_the_source_are_removed(self):
        src = self.make_source()
        locked = os.path.join(src, "skill", "viewer")
        write(os.path.join(locked, "review.py"), 400)
        os.chmod(os.path.join(locked, "review.py"), 0o444)
        os.chmod(locked, 0o555)
        os.chmod(os.path.dirname(locked), 0o555)
        e = self.engine()
        rec = e.make_archive([src], self.home, "old-project", gz=False, auto_delete=True, label="old-project")
        e.uploaded = {rec["tar"]}
        self.assertEqual(e.finalize(all_archives=False)["removed"], 1)
        self.assertFalse(os.path.exists(src))

    def test_source_that_only_lost_files_is_still_removed(self):
        # an interrupted removal, or the owner deleting part of it: what is left is exactly as archived
        src = self.make_source()
        e = self.engine()
        rec = e.make_archive([src], self.home, "old-project", gz=False, auto_delete=True, label="old-project")
        os.remove(os.path.join(src, "data", "table.csv"))
        e.uploaded = {rec["tar"]}
        self.assertEqual(e.finalize(all_archives=False)["removed"], 1)
        self.assertFalse(os.path.exists(src))

    def test_source_with_a_new_file_is_kept(self):
        src = self.make_source()
        e = self.engine()
        rec = e.make_archive([src], self.home, "old-project", gz=False, auto_delete=True, label="old-project")
        write(os.path.join(src, "added-later.txt"), 50)   # not in the archive
        e.uploaded = {rec["tar"]}
        self.assertEqual(e.finalize(all_archives=False)["removed"], 0)
        self.assertTrue(os.path.isfile(os.path.join(src, "added-later.txt")))

    def test_manual_archive_is_not_removed_by_the_daily_pass(self):
        src = self.make_source()
        e = self.engine()
        rec = e.make_archive([src], self.home, "keep", gz=False, auto_delete=False, label="keep")
        e.uploaded = {rec["tar"]}
        self.assertEqual(e.finalize(all_archives=False)["removed"], 0)
        self.assertEqual(e.finalize(all_archives=True)["removed"], 1)


class CacheWhitelist(EngineCase):
    def test_only_cache_paths_may_be_deleted(self):
        e = self.engine()
        h = self.home
        for path in (f"{h}/Library/Caches/pip", f"{h}/.npm/_cacache", f"{h}/.cache/uv",
                     f"{h}/Projects/site/.next", f"{h}/Projects/tool/__pycache__",
                     f"{h}/Library/Application Support/Code/CachedData"):
            self.assertTrue(e.allowed_delete(path), path)
        for path in ("/", h, f"{h}/Documents", f"{h}/Projects", f"{h}/Projects/site", f"{h}/Library/Caches",
                     f"{h}/Library/Preferences", f"{h}/.cache/puppeteer", f"{h}/.cache/chrome-devtools-mcp/profile",
                     f"{h}/Library/Caches/../Preferences", f"{h}/Elsewhere/__pycache__",
                     f"{h}/Library/Application Support/Code/User"):
            self.assertFalse(e.allowed_delete(path), path)

    def test_safe_remove_refuses_other_paths(self):
        e = self.engine()
        doc = write(os.path.join(self.home, "Documents", "thesis.txt"), 100)
        with self.assertRaises(PermissionError):
            e.safe_remove(doc)
        self.assertTrue(os.path.isfile(doc))
        cache = os.path.join(self.home, "Library", "Caches", "pip")
        write(os.path.join(cache, "wheel.bin"), 50_000)
        e.safe_remove(cache)
        self.assertFalse(os.path.exists(cache))


class Folders(EngineCase):
    def test_rules_for_watched_folders(self):
        e = self.engine(folders=())
        for bad in (self.home, os.path.join(self.home, "Library"), "/Applications",
                    os.path.join(self.home, "missing")):
            with self.assertRaises(SystemExit, msg=bad):
                e.add_folder(bad)
        e.add_folder(self.projects)
        self.assertEqual(e.load_config()["folders"], ["~/Projects"])
        e = self.engine(folders=("~/Projects",))
        inner = os.path.join(self.projects, "inner")
        os.makedirs(inner)
        with self.assertRaises(SystemExit):
            e.add_folder(inner)            # overlaps a watched folder
        e.remove_folder(self.projects)
        self.assertEqual(e.load_config()["folders"], [])


class Texts(EngineCase):
    def test_every_text_exists_in_both_languages_with_the_same_fields(self):
        e = self.engine()
        fields = lambda s: sorted(name for _, name, _, _ in string.Formatter().parse(s) if name)
        for key, (en, ru) in e.STR.items():
            self.assertTrue(en and ru, key)
            self.assertEqual(fields(en), fields(ru), key)

    def test_scan_speaks_the_chosen_language(self):
        e = self.engine()
        e.LANG = "ru"
        titles = [c["title"] for c in e.demo_data()["categories"]]
        self.assertIn("Корзина", titles)
        e.LANG = "en"
        self.assertIn("Trash", [c["title"] for c in e.demo_data()["categories"]])
        self.assertEqual(e.fmt_size(1_500_000_000), "1.5 GB")
        e.LANG = "ru"
        self.assertEqual(e.fmt_size(1_500_000_000), "1,5 ГБ")


if __name__ == "__main__":
    unittest.main(verbosity=2 if "-v" in sys.argv else 1)
