#!/usr/bin/python3
"""icloud-offload — free disk space on a Mac by keeping big idle files in iCloud Drive.

The engine behind the Free Space app. It runs unattended once a day and can be driven by hand.

Daily run (no arguments):
  1. offload   In the folders listed in the config, files of at least `min_size_mb` with a video,
               audio, archive or design extension that were not opened or changed for
               `idle_days`, are not tracked by git and are outside dependency/build folders,
               move to iCloud Drive/Mac-offload/<folder name>/<same path>. A symlink stays at
               the old path, so projects keep working: opening it downloads the file when needed.
  2. evict     Offloaded files idle for `idle_days`, and verified archives, lose their local
               copy once iCloud has uploaded them (cloud icon). Nothing is evicted before upload.
  3. finalize  Archives made with --archive-dir: when the tar is verified and uploaded and the
               source folder has not changed since, the source folder is removed.

By hand:
  --status                       summary
  --dry-run [--limit N]          show what step 1 would move
  --offload-only [--limit N]     run step 1 only
  --evict-only                   run step 2 only
  --restore PATH                 bring an offloaded file back to its old place
  --archive-dir DIR [--gzip]     pack DIR into Mac-offload/archives; step 3 removes DIR later
  --archive PATH... --base DIR --name NAME [--gzip]
                                 pack paths into one archive; the source is not removed by itself
  --finalize-all                 step 3 for every verified archive
  --add-folder PATH              watch a folder        --remove-folder PATH   stop watching it
  --show-config                  the current settings as JSON
For the app:
  --scan-json                    what can be freed now, by category, as one JSON object
  --apply-json ID [ID...]        free the chosen categories; progress as JSON lines
                                 (ID is a category, or category/entry, e.g. dev-caches/pip)
  --demo                         with the two above: made-up numbers, nothing is read or touched
  --check-delete PATH            say whether the cache whitelist allows deleting PATH
  --lang en|ru                   language of the texts (default: the system language)

Config: ~/Library/Application Support/icloud-offload/config.json
Log:    ~/Library/Logs/icloud-offload.log
"""
import argparse
import fcntl
import glob
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import time
import unicodedata
import uuid
from datetime import datetime

HOME = os.path.expanduser("~")
ICLOUD = os.path.join(HOME, "Library", "Mobile Documents", "com~apple~CloudDocs")
OFFLOAD = os.path.join(ICLOUD, "Mac-offload")
ARCHIVES = os.path.join(OFFLOAD, "archives")
STATE = os.path.join(HOME, "Library", "Application Support", "icloud-offload")
CONFIG = os.path.join(STATE, "config.json")
MANIFEST = os.path.join(STATE, "manifest.jsonl")
ARCHIVE_STATE = os.path.join(STATE, "archives")
TMP = os.path.join(STATE, "tmp")
LOG = os.path.join(HOME, "Library", "Logs", "icloud-offload.log")
TOOL = os.path.join(os.path.dirname(os.path.realpath(__file__)), "icloud-tool")  # built next to this file

DEFAULTS = {"folders": [], "min_size_mb": 10, "idle_days": 5, "session_days": 14}
EXTS = {
    ".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi",            # video
    ".wav", ".mp3", ".m4a", ".aac", ".aif", ".aiff", ".flac",   # audio
    ".zip", ".tar", ".tgz", ".gz", ".7z", ".rar", ".dmg",       # archives
    ".fig", ".psd", ".psb", ".ai", ".indd", ".sketch",          # design sources
    ".pdf",
}
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", ".next", "site-packages", "__pycache__", ".worktrees"}
ARCHIVE_SKIP = {"node_modules", ".venv", "venv", ".next", "__pycache__"}  # rebuildable, not archived
SF_DATALESS = 0x40000000  # st_flags bit of an evicted (cloud-only) file


# ---------- config ----------

def load_config():
    cfg = dict(DEFAULTS)
    try:
        with open(CONFIG, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            cfg.update({k: data[k] for k in DEFAULTS if k in data})
    except (OSError, ValueError):
        pass
    return cfg


def save_config(cfg):
    os.makedirs(STATE, exist_ok=True)
    tmp = CONFIG + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, CONFIG)


def expand(path):
    return os.path.abspath(os.path.expanduser(path))


def display(path):
    """A path the way people write it: ~/Downloads/x instead of /Users/name/Downloads/x."""
    return "~" + path[len(HOME):] if path == HOME or path.startswith(HOME + "/") else path


CFG = load_config()
FOLDERS = list(dict.fromkeys(expand(p) for p in CFG["folders"]))
MIN_SIZE = int(float(CFG["min_size_mb"]) * 1024 * 1024)
IDLE_DAYS = float(CFG["idle_days"])
SESSION_DAYS = float(CFG["session_days"])


def folder_dest(folder):
    """Where a watched folder's files go in iCloud: Mac-offload/<folder name>, numbered on a name clash."""
    seen = {}
    for f in FOLDERS:
        base = os.path.basename(f.rstrip("/")) or "root"
        if base == "archives":  # reserved for the archives folder
            base = "archives-folder"
        seen[base] = seen.get(base, 0) + 1
        if f == folder:
            return os.path.join(OFFLOAD, base if seen[base] == 1 else f"{base}-{seen[base]}")
    raise KeyError(folder)


# ---------- texts (English and Russian) ----------

LANG = "en"
STR = {
    "title.evict": ("Already in iCloud", "Уже в iCloud"),
    "title.app-caches": ("App caches", "Кэши программ"),
    "title.dev-caches": ("Developer caches", "Кэши разработки"),
    "title.offload": ("Large files → iCloud", "Большие файлы → iCloud"),
    "title.sessions": ("Old Claude and Codex sessions", "Старые сессии Claude и Codex"),
    "title.trash": ("Trash", "Корзина"),
    # one line each: the app window shows all six categories without scrolling
    "detail.evict": ("Local copies of what is already in iCloud. macOS gives the space back as needed.",
                     "Копии того, что уже в iCloud. macOS отдаёт это место по мере надобности."),
    "detail.app-caches": ("Temporary files of browsers and apps. Running apps are skipped.",
                          "Временные файлы браузеров и программ. Открытые программы пропускаются."),
    "detail.dev-caches": ("npm, pip, Homebrew, uv packages and build folders. They download again.",
                          "Пакеты npm, pip, Homebrew, uv и сборочные папки. Скачаются заново."),
    "detail.offload": ("Video, archives, design files from {mb} MB, idle for {days} days. A link stays.",
                       "Видео, архивы и дизайн от {mb} МБ, не открытые {days} дн. Останется ссылка."),
    "detail.offload.nofolders": ("No folders chosen yet. Press “Folders…” to pick where to look.",
                                 "Папки не выбраны. Нажми «Папки…», чтобы указать, где искать."),
    "detail.sessions": ("Older than {days} days: packed into an iCloud archive, gone from “resume”.",
                        "Старше {days} дней: в архив iCloud. Из списка «продолжить» пропадут."),
    "detail.trash": ("Deleted permanently.", "Удаляется навсегда."),
    "name.updaters": ("Updaters and leftovers", "Обновления и остатки программ"),
    "name.codex": ("Codex and ChatGPT", "Codex и ChatGPT"),
    "name.npx": ("npx (unused packages)", "npx (неиспользуемые пакеты)"),
    "name.earshot": ("earshot (decoded audio)", "earshot (раскодированный звук)"),
    "name.next": (".next (Next.js builds)", ".next (сборки Next.js)"),
    "name.trash": ("Trash", "Корзина"),
    "name.archive_source": ("source of archive {label}", "исходник архива {label}"),
    "name.codex_images": ("Codex · images", "Codex · картинки"),
    "blocked.app": ("the app is running", "программа открыта"),
    "blocked.in_use": ("in use by a running program", "используется работающей программой"),
    "blocked.next": ("next dev is running", "запущен next dev"),
    "note.skipped": ("skipped: {names}", "пропущено: {names}"),
    "note.uploading": ("still uploading to iCloud: {n}", "ещё загружается в iCloud: {n}"),
    "note.evicted": ("released {n} local copies ({size}); macOS gives that space back when it is needed",
                     "выгружено копий: {n} ({size}); macOS отдаст это место, когда оно понадобится"),
    "note.offloaded": ("moved {n} files ({size}); the space is freed after the upload to iCloud",
                       "перенесено файлов: {n} ({size}); место освободится после загрузки в iCloud"),
    "note.archived": ("packed archives: {n} ({size}); removed from the Mac after the upload to iCloud",
                      "упаковано архивов: {n} ({size}); с Мака удалятся после загрузки в iCloud"),
    "warn.access": ("No access to {what}, so part of the list is empty. Allow it in System Settings → "
                    "Privacy & Security → Files and Folders → Free Space.",
                    "Нет доступа к {what}, поэтому часть списка пустая. Разреши доступ: Системные настройки "
                    "→ Конфиденциальность и безопасность → Файлы и папки → «Освободить место»."),
    "warn.icloud": ("iCloud Drive is off on this Mac, so files cannot be moved to the cloud. "
                    "Turn it on in System Settings → Apple Account → iCloud → Drive.",
                    "iCloud Drive на этом Маке выключен, поэтому переносить файлы в облако некуда. "
                    "Включи его: Системные настройки → Аккаунт Apple → iCloud → Drive."),
    "warn.missing": ("The folder {what} no longer exists.", "Папки {what} больше нет."),
    "what.icloud": ("iCloud Drive", "iCloud Drive"),
    "err.unknown": ("unknown category", "неизвестная категория"),
    "err.busy": ("The automatic offload is running right now. Try again in a minute.",
                 "Сейчас идёт автоматическая выгрузка. Попробуй через минуту."),
    "err.trash": ("Finder did not empty the Trash", "Finder не очистил Корзину"),
    "err.no_path": ("no such path: {path}", "нет такого пути: {path}"),
    "err.not_inside": ("{path} is not inside {base}", "{path} не лежит внутри {base}"),
    "err.claimed": ("{path} is already part of an unfinished archive", "{path} уже есть в незавершённом архиве"),
    "err.archive_args": ("--archive needs --base and --name", "--archive требует --base и --name"),
    "err.not_in_log": ("not in the offload log: {path}", "в журнале выгрузки нет: {path}"),
    "err.not_link": ("the old place does not hold a link to iCloud, nothing changed: {path}",
                     "на старом месте не ссылка на iCloud, ничего не меняю: {path}"),
    "err.not_in_icloud": ("the file is not in iCloud: {path}", "файла нет в iCloud: {path}"),
    "err.size": ("the size differs after the download, nothing changed",
                 "размер не совпал после скачивания, ничего не меняю"),
    "err.folder.missing": ("not a folder: {path}", "это не папка: {path}"),
    "err.folder.forbidden": ("this folder cannot be watched: {path}", "эту папку выбирать нельзя: {path}"),
    "err.folder.overlap": ("it overlaps a folder that is already watched: {other}",
                           "она пересекается с уже выбранной папкой: {other}"),
    "err.folder.unknown": ("this folder is not watched: {path}", "этой папки нет в списке: {path}"),
    "cli.dry_total": ("{n} files, {size} would go to iCloud", "{n} файлов, {size} ушли бы в iCloud"),
    "cli.status": ("Offloaded files: {n}; cloud only {cloud}, still on disk too {local}",
                   "Выгружено файлов: {n}; только в облаке {cloud}, ещё и на диске {local}"),
    "cli.status.archive": ("  archive {label}: {n} files, {size} -> tar {tar}; {state}",
                           "  архив {label}: {n} файлов, {size} -> tar {tar}; {state}"),
    "cli.source_removed": ("source removed {when}", "исходник удалён {when}"),
    "cli.source_kept": ("source still on the Mac", "исходник на месте"),
    "unit.gb": ("GB", "ГБ"),
    "unit.mb": ("MB", "МБ"),
    "unit.lt1mb": ("less than 1 MB", "меньше 1 МБ"),
}


def T(key, **kw):
    text = STR[key][1 if LANG == "ru" else 0]
    return text.format(**kw) if kw else text


def detect_lang():
    value = os.environ.get("FREESPACE_LANG", "")
    if not value:
        r = subprocess.run(["defaults", "read", "-g", "AppleLanguages"], capture_output=True, text=True)
        m = re.search(r"[A-Za-z]{2}", r.stdout)
        value = m.group(0) if m else "en"
    return "ru" if value.lower().startswith("ru") else "en"


def fmt_size(n):
    """Sizes the way Finder shows them: 1 GB = 1 000 000 000 bytes."""
    if n >= 950_000_000:
        number, unit = f"{n / 1e9:.1f}", T("unit.gb")
    elif n >= 1_000_000:
        number, unit = f"{n / 1e6:.0f}", T("unit.mb")
    else:
        return T("unit.lt1mb") if n > 0 else "0 " + T("unit.mb")
    return f"{number.replace('.', ',') if LANG == 'ru' else number} {unit}"


# ---------- helpers ----------

def now_iso():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


QUIET = False  # JSON modes keep stdout for JSON only; the log file still gets every line


def log(msg):
    line = f"{now_iso()} {msg}"
    if not QUIET:
        print(line, flush=True)
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def gb(n):
    return f"{n / 1024 ** 3:.2f} GB"


def nfc(p):
    return unicodedata.normalize("NFC", p)


def manifest_add(entry):
    os.makedirs(STATE, exist_ok=True)
    entry = dict(entry, at=now_iso())
    with open(MANIFEST, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def manifest_entries():
    if not os.path.exists(MANIFEST):
        return []
    out = []
    with open(MANIFEST, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


def idle_days(st):
    return (time.time() - max(st.st_mtime, st.st_atime)) / 86400


def run_tool(cmd, paths):
    """Run icloud-tool on paths in batches; return list of output rows (split by tab)."""
    rows = []
    if paths and not os.path.exists(TOOL):  # not built: nothing counts as uploaded, so nothing is removed
        log(f"icloud-tool is missing next to the engine ({TOOL}); run install.sh")
        return rows
    for i in range(0, len(paths), 100):
        r = subprocess.run([TOOL, cmd] + paths[i:i + 100], capture_output=True, text=True)
        rows += [ln.split("\t") for ln in r.stdout.splitlines() if ln.strip()]
    return rows


def is_uploaded(path):
    rows = run_tool("status", [path])
    return bool(rows) and len(rows[0]) >= 2 and rows[0][1] == "true"


def git_tracked(root):
    r = subprocess.run(["git", "-C", root, "ls-files", "-z"], capture_output=True)
    if r.returncode != 0:
        return set()
    return {nfc(os.path.join(root, os.fsdecode(p))) for p in r.stdout.split(b"\0") if p}


def is_open(path):
    r = subprocess.run(["lsof", "-t", "--", path], capture_output=True)
    return bool(r.stdout.strip())


def under_any(path, roots):
    return any(path == r or path.startswith(r.rstrip("/") + "/") for r in roots)


# ---------- archives ----------

def archive_records():
    out = []
    if os.path.isdir(ARCHIVE_STATE):
        for name in sorted(os.listdir(ARCHIVE_STATE)):
            if name.endswith(".json"):
                with open(os.path.join(ARCHIVE_STATE, name), encoding="utf-8") as f:
                    out.append(json.load(f))
    return out


def save_record(rec):
    os.makedirs(ARCHIVE_STATE, exist_ok=True)
    tmp = os.path.join(ARCHIVE_STATE, rec["id"] + ".json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(rec, f, ensure_ascii=False)
    os.replace(tmp, os.path.join(ARCHIVE_STATE, rec["id"] + ".json"))


def pending_sources():
    return [nfc(s) for r in archive_records() if not r.get("finalized") for s in r["sources"]]


def snapshot(sources, base):
    """rel path -> [size, mtime_ns, kind] for every file and symlink under sources (no following)."""
    snap = {}

    def add(p):
        st = os.lstat(p)
        if stat.S_ISREG(st.st_mode):
            snap[os.path.relpath(p, base)] = [st.st_size, st.st_mtime_ns, "f"]
        elif stat.S_ISLNK(st.st_mode):
            snap[os.path.relpath(p, base)] = [0, st.st_mtime_ns, "l"]

    for s in sources:
        if os.path.islink(s) or os.path.isfile(s):
            add(s)
            continue
        for dirpath, dirnames, filenames in os.walk(s):
            dirnames[:] = [d for d in dirnames if d not in ARCHIVE_SKIP]
            for d in dirnames:
                if os.path.islink(os.path.join(dirpath, d)):
                    add(os.path.join(dirpath, d))
            for fn in filenames:
                add(os.path.join(dirpath, fn))
    return snap


def make_archive(sources, base, name, gz, auto_delete, label):
    sources = [os.path.abspath(s) for s in sources]
    base = os.path.abspath(base)
    for s in sources:
        if not os.path.lexists(s):
            raise SystemExit(T("err.no_path", path=s))
        if os.path.commonpath([s, base]) != base:
            raise SystemExit(T("err.not_inside", path=s, base=base))
    claimed = pending_sources()
    for s in sources:
        if under_any(nfc(s), claimed) or any(under_any(c, [nfc(s)]) for c in claimed):
            raise SystemExit(T("err.claimed", path=s))
    snap = snapshot(sources, base)
    total = sum(v[0] for v in snap.values())
    os.makedirs(TMP, exist_ok=True)
    os.makedirs(ARCHIVES, exist_ok=True)
    ext = ".tar.gz" if gz else ".tar"
    final = os.path.join(ARCHIVES, name + ext)
    if os.path.lexists(final):
        final = os.path.join(ARCHIVES, f"{name}-{datetime.now():%Y%m%d-%H%M%S}{ext}")
    tmp = os.path.join(TMP, os.path.basename(final) + ".partial")
    log(f"archive {label}: {len(snap)} files, {gb(total)} -> {final}")
    kwargs = {"compresslevel": 3} if gz else {}

    def skip_rebuildable(ti):
        return None if ARCHIVE_SKIP & set(ti.name.split("/")) else ti

    with tarfile.open(tmp, "w:gz" if gz else "w", **kwargs) as t:
        for s in sources:
            t.add(s, arcname=os.path.relpath(s, base), recursive=True, filter=skip_rebuildable)
    got = {}
    with tarfile.open(tmp, "r:*") as t:
        for m in t:
            if m.isfile():
                got[m.name] = m.size
            elif m.issym():
                got[m.name] = "link"
    expect = {rel: (v[0] if v[2] == "f" else "link") for rel, v in snap.items()}
    if got != expect:
        missing = len(set(expect) - set(got))
        extra = len(set(got) - set(expect))
        diff = sum(1 for k in set(got) & set(expect) if got[k] != expect[k])
        os.remove(tmp)
        log(f"archive {label}: VERIFY FAILED (missing {missing}, extra {extra}, size diff {diff}); nothing changed")
        return None
    os.rename(tmp, final)
    rec = {"id": uuid.uuid4().hex[:12], "label": label, "tar": final, "sources": sources, "base": base,
           "gzip": gz, "auto_delete": auto_delete, "created": now_iso(), "verified": True,
           "finalized": None, "file_count": len(snap), "bytes": total,
           "tar_bytes": os.path.getsize(final), "files": snap}
    save_record(rec)
    manifest_add({"type": "archive", "id": rec["id"], "label": label, "tar": final,
                  "sources": sources, "files": len(snap), "bytes": total})
    log(f"archive {label}: verified {len(snap)} files, tar {gb(rec['tar_bytes'])}, id {rec['id']}")
    return rec


def finalizable(rec):
    """(sources still on disk, reason they cannot be removed yet or None)."""
    existing = [s for s in rec["sources"] if os.path.lexists(s)]
    if not os.path.exists(rec["tar"]):
        return existing, "tar is missing"
    if not is_uploaded(rec["tar"]):
        return existing, "tar not uploaded to iCloud yet"
    # Every file still on disk must be exactly as it was archived. Files that are gone are fine:
    # that is an interrupted removal or the owner deleting part of it, and the archive has them.
    recorded = rec["files"]
    for rel, now in snapshot(existing, rec["base"]).items():
        if recorded.get(rel) != now:
            return existing, "source changed after archiving (re-archive it)"
    return existing, None


def remove_tree(path):
    """Delete a file or a folder, read-only folders included."""
    if os.path.islink(path) or not os.path.isdir(path):
        os.remove(path)
        return

    def unlock(folder):  # entries of a folder without write permission cannot be unlinked
        mode = stat.S_IMODE(os.lstat(folder).st_mode)
        if mode & 0o700 != 0o700:
            os.chmod(folder, mode | 0o700)

    unlock(path)
    for dirpath, dirnames, _ in os.walk(path):  # top-down: a folder is unlocked before it is entered
        for d in dirnames:
            full = os.path.join(dirpath, d)
            if not os.path.islink(full):
                unlock(full)
    shutil.rmtree(path)


def finalize(all_archives):
    removed = removed_bytes = waiting = 0
    for rec in archive_records():
        if rec.get("finalized") or not rec.get("verified"):
            continue
        if not (rec.get("auto_delete") or all_archives):
            continue
        existing, why = finalizable(rec)
        if why:
            waiting += 1
            log(f"finalize {rec['label']}: {why}, skipped")
            continue
        freed = sum(du_many(existing).values())
        for s in existing:
            remove_tree(s)
        rec["finalized"] = now_iso()
        save_record(rec)
        removed += 1
        removed_bytes += freed
        log(f"finalize {rec['label']}: source removed ({rec['file_count']} files, {gb(rec['bytes'])}); "
            f"archive stays in iCloud: {rec['tar']}")
    return {"removed": removed, "bytes": removed_bytes, "waiting": waiting}


# ---------- offload / evict / restore ----------

def scan_candidates():
    """[(path, size, folder)] of files that step 1 would move now."""
    claimed = pending_sources()
    out = []
    for folder in FOLDERS:
        if not os.path.isdir(folder):
            continue
        tracked = set()
        found = []
        for dirpath, dirnames, filenames in os.walk(folder):
            if ".git" in dirnames or ".git" in filenames:
                tracked |= git_tracked(dirpath)
            dirnames[:] = [d for d in dirnames
                           if d not in SKIP_DIRS and not under_any(nfc(os.path.join(dirpath, d)), claimed)]
            for fn in filenames:
                if os.path.splitext(fn)[1].lower() not in EXTS:
                    continue
                p = os.path.join(dirpath, fn)
                try:
                    st = os.lstat(p)
                except OSError:
                    continue
                if not stat.S_ISREG(st.st_mode) or st.st_size < MIN_SIZE or idle_days(st) < IDLE_DAYS:
                    continue
                found.append((p, st.st_size))
        out += [(p, s, folder) for p, s in found if nfc(p) not in tracked]
    return out


def offload(dry_run=False, limit=None):
    cands = scan_candidates()
    if limit:
        cands = cands[:limit]
    total = sum(s for _, s, _ in cands)
    if dry_run:
        for p, s, _ in cands:
            print(f"{s / 1024 ** 2:8.0f} MB  {display(p)}")
        print(T("cli.dry_total", n=len(cands), size=fmt_size(total)))
        return None
    moved = skipped = 0
    moved_bytes = 0
    if cands and not os.path.isdir(ICLOUD):
        log("offload: iCloud Drive is not available, nothing moved")
        return {"moved": 0, "bytes": 0, "skipped": len(cands)}
    for p, size, folder in cands:
        if is_open(p):
            skipped += 1
            log(f"skip (open): {p}")
            continue
        dest = os.path.join(folder_dest(folder), os.path.relpath(p, folder))
        if os.path.lexists(dest):
            skipped += 1
            log(f"skip (already in iCloud): {dest}")
            continue
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        try:
            os.rename(p, dest)  # same volume as iCloud Drive: instant, and the file stays whole
        except OSError as e:
            skipped += 1
            log(f"skip (cannot move): {p}: {e}")
            continue
        try:
            os.symlink(dest, p)
        except OSError as e:
            os.rename(dest, p)
            skipped += 1
            log(f"skip (symlink failed, file put back): {p}: {e}")
            continue
        manifest_add({"type": "file", "orig": p, "dest": dest, "size": size})
        moved += 1
        moved_bytes += size
    log(f"offload: moved {moved} files ({gb(moved_bytes)}) to iCloud, skipped {skipped}")
    return {"moved": moved, "bytes": moved_bytes, "skipped": skipped}


def evict(manual=False):
    """manual=True (the Free up button): evict everything already uploaded, idle or not."""
    targets = []
    for dirpath, _, filenames in os.walk(OFFLOAD):
        in_archives = under_any(dirpath, [ARCHIVES])
        for fn in filenames:
            if fn.startswith("."):
                continue
            p = os.path.join(dirpath, fn)
            try:
                st = os.lstat(p)
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode) or st.st_flags & SF_DATALESS:
                continue
            if not manual and not in_archives and idle_days(st) < IDLE_DAYS:
                continue
            targets.append((p, st.st_size))
    if not targets:
        log("evict: nothing to evict")
        return {"freed": 0, "files": 0, "waiting": 0}
    sizes = dict(targets)
    rows = run_tool("evict", [p for p, _ in targets])
    done = [r[1] for r in rows if r[0] == "evicted"]
    waiting = sum(1 for r in rows if r[0] == "not-uploaded")
    errors = [r for r in rows if r[0] == "error"]
    for r in errors[:5]:
        log(f"evict error: {r[1]}: {r[-1]}")
    freed = sum(sizes.get(p, 0) for p in done)
    log(f"evict: freed {gb(freed)} ({len(done)} files), waiting for upload {waiting}, errors {len(errors)}")
    return {"freed": freed, "files": len(done), "waiting": waiting}


def restore(path):
    path = os.path.abspath(path)
    entry = None
    for e in manifest_entries():
        if e.get("type") == "file" and path in (e["orig"], e["dest"]):
            entry = e
    if not entry:
        raise SystemExit(T("err.not_in_log", path=path))
    orig, dest = entry["orig"], entry["dest"]
    if not (os.path.islink(orig) and os.readlink(orig) == dest):
        raise SystemExit(T("err.not_link", path=orig))
    if not os.path.exists(dest):
        raise SystemExit(T("err.not_in_icloud", path=dest))
    tmp = orig + ".restoring"
    shutil.copy2(dest, tmp)  # reading the file downloads it if it is cloud-only
    if os.path.getsize(tmp) != entry["size"]:
        os.remove(tmp)
        raise SystemExit(T("err.size"))
    os.remove(orig)
    os.rename(tmp, orig)
    os.utime(orig, (time.time(), os.stat(orig).st_mtime))  # fresh access time: idle_days of grace
    os.remove(dest)
    manifest_add({"type": "restored", "orig": orig, "dest": dest, "size": entry["size"]})
    log(f"restore: {orig} ({gb(entry['size'])}) is local again")


def status():
    files = {}
    for e in manifest_entries():
        if e.get("type") == "file":
            files[e["orig"]] = e
        elif e.get("type") == "restored":
            files.pop(e["orig"], None)
    local = cloud = 0
    for e in files.values():
        try:
            st = os.lstat(e["dest"])
            if st.st_flags & SF_DATALESS:
                cloud += e["size"]
            else:
                local += e["size"]
        except OSError:
            pass
    print(T("cli.status", n=len(files), cloud=fmt_size(cloud), local=fmt_size(local)))
    for r in archive_records():
        state = T("cli.source_removed", when=r["finalized"]) if r.get("finalized") else T("cli.source_kept")
        print(T("cli.status.archive", label=r["label"], n=r["file_count"], size=fmt_size(r["bytes"]),
                tar=fmt_size(r["tar_bytes"]), state=state))


# ---------- watched folders ----------

def config_json():
    return {"folders": [display(f) for f in FOLDERS], "min_size_mb": CFG["min_size_mb"],
            "idle_days": CFG["idle_days"], "session_days": CFG["session_days"],
            "icloud": os.path.isdir(ICLOUD)}


def add_folder(path):
    folder = os.path.realpath(expand(path))
    if not os.path.isdir(folder):
        raise SystemExit(T("err.folder.missing", path=display(folder)))
    forbidden = folder in ("/", HOME, os.path.join(HOME, "Library")) \
        or under_any(folder, [os.path.join(HOME, "Library"), "/System", "/Library", "/Applications"]) \
        or os.stat(folder).st_dev != os.stat(HOME).st_dev  # another disk: a file cannot simply move to iCloud
    if forbidden:
        raise SystemExit(T("err.folder.forbidden", path=display(folder)))
    for other in FOLDERS:
        if under_any(folder, [other]) or under_any(other, [folder]):
            raise SystemExit(T("err.folder.overlap", other=display(other)))
    CFG["folders"] = [display(f) for f in FOLDERS + [folder]]
    save_config(CFG)


def remove_folder(path):
    folder = os.path.realpath(expand(path))
    keep = [f for f in FOLDERS if f != folder and os.path.realpath(f) != folder]
    if len(keep) == len(FOLDERS):
        raise SystemExit(T("err.folder.unknown", path=display(folder)))
    CFG["folders"] = [display(f) for f in keep]
    save_config(CFG)


# ---------- Free Space app: scan and apply as JSON ----------

CACHES = os.path.join(HOME, "Library", "Caches")
CODE = os.path.join(HOME, "Library", "Application Support", "Code")
UUID_RE = re.compile(r"^([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})(\.jsonl)?$")

# key, name shown in the app ("@key" = a translated text), paths (globs allowed),
# app that must be closed (regex on its name) or None
APP_CACHES = [
    ("brave", "Brave", [f"{CACHES}/BraveSoftware", f"{CACHES}/com.brave.Browser"], "Brave Browser"),
    ("firefox", "Firefox", [f"{CACHES}/Firefox"], "Firefox"),
    ("chrome", "Google Chrome", [f"{CACHES}/Google"], "Google Chrome"),
    ("telegram", "Telegram", [f"{CACHES}/ru.keepcoder.Telegram"], "Telegram"),
    ("codex", "@name.codex", [f"{CACHES}/Codex"], "(Codex Web GPT|ChatGPT)"),
    ("adobe", "Adobe", [f"{CACHES}/Adobe", f"{HOME}/Library/Logs/Adobe"], "Adobe (Photoshop|Illustrator|Acrobat)"),
    ("vscode", "VS Code", [f"{CODE}/Cache", f"{CODE}/CachedData", f"{CODE}/CachedExtensionVSIXs",
                           f"{CODE}/WebStorage/*/CacheStorage"], "Visual Studio Code"),
    ("updaters", "@name.updaters",
     [f"{CACHES}/web-updater", f"{CACHES}/ledger-live-desktop-updater", f"{CACHES}/puccinialin",
      f"{CACHES}/Comet", f"{CACHES}/Yandex"], None),
]
DEV_CACHES = [
    ("npm", "npm", [f"{HOME}/.npm/_cacache"], None),
    ("pip", "pip", [f"{CACHES}/pip"], None),
    ("brew", "Homebrew", [f"{CACHES}/Homebrew"], None),
    ("js", "bun, electron, node-gyp", [f"{CACHES}/bun", f"{CACHES}/electron", f"{CACHES}/node-gyp"], None),
    ("earshot", "@name.earshot", [f"{HOME}/.cache/earshot/decoded"], None),
]
# Never deleted although they sit in cache folders: browser profiles with logins, browsers for scrapers.
KEEP = [f"{HOME}/.cache/chrome-devtools-mcp", f"{HOME}/.cache/puppeteer", f"{CACHES}/ms-playwright"]
DELETE_ROOTS = [CACHES, f"{HOME}/.cache", f"{HOME}/.npm", f"{HOME}/Library/Logs/Adobe"]
CODE_CACHE_NAMES = {"Cache", "CachedData", "CachedExtensionVSIXs", "CacheStorage"}
BUILD_DIR_NAMES = {".next", "__pycache__"}
APPLY_ORDER = ["evict", "app-caches", "dev-caches", "trash", "offload", "sessions"]


def emit(obj):
    sys.stdout.buffer.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
    sys.stdout.buffer.flush()


def label(name):
    return T(name[1:]) if name.startswith("@") else name


def disk_free():
    st = os.statvfs("/System/Volumes/Data")
    return st.f_bavail * st.f_frsize, st.f_blocks * st.f_frsize


def du_many(paths):
    """path -> bytes on disk (du -sk), for the paths that exist and are readable."""
    out = {}
    for i in range(0, len(paths), 200):
        r = subprocess.run(["du", "-sk", "--"] + paths[i:i + 200], capture_output=True, text=True)
        for ln in r.stdout.splitlines():
            kb, _, p = ln.partition("\t")
            if kb.strip().isdigit():
                out[p] = int(kb) * 1024
    return out


def du_bytes(path):
    return du_many([path]).get(path, 0) if os.path.lexists(path) else 0


def app_running(rx):
    if not rx:
        return False
    r = subprocess.run(["pgrep", "-a", "-f", rx + r"[^/]*\.app/Contents/MacOS/"], capture_output=True)
    return r.returncode == 0


def allowed_delete(path):
    """True only for cache paths this tool may delete (defence against a wrong path in the tables)."""
    p = os.path.abspath(path)
    p = os.path.join(os.path.realpath(os.path.dirname(p)), os.path.basename(p))  # resolve parents, keep the leaf
    for k in map(os.path.realpath, KEEP):
        if p == k or p.startswith(k + "/") or k.startswith(p + "/"):
            return False
    for root in map(os.path.realpath, DELETE_ROOTS):
        if p.startswith(root + "/") or (p == root and root.endswith("/Logs/Adobe")):
            return True
    if p.startswith(os.path.realpath(CODE) + "/") and os.path.basename(p) in CODE_CACHE_NAMES:
        return True
    if os.path.basename(p) in BUILD_DIR_NAMES and under_any(os.path.dirname(p), map(os.path.realpath, FOLDERS)):
        return True
    return False


def safe_remove(path):
    """Delete a whitelisted cache path and return the bytes freed; refuse anything else."""
    if not allowed_delete(path):
        raise PermissionError(f"refusing to delete a path outside the cache whitelist: {path}")
    before = du_bytes(path)
    if os.path.islink(path) or os.path.isfile(path):
        os.remove(path)
    else:
        shutil.rmtree(path, ignore_errors=True)
    return max(0, before - du_bytes(path))


def expand_globs(paths):
    out = []
    for p in paths:
        out += sorted(glob.glob(p)) if "*" in p else ([p] if os.path.lexists(p) else [])
    return out


def table_entries(table):
    entries = []
    for key, name, paths, guard in table:
        existing = expand_globs(paths)
        if existing:
            entries.append({"key": key, "name": label(name), "paths": existing,
                            "bytes": sum(du_many(existing).values()),
                            "blocked": T("blocked.app") if app_running(guard) else None})
    return entries


def build_dirs():
    out = []
    for folder in FOLDERS:
        for dirpath, dirnames, _ in os.walk(folder):
            out += [os.path.join(dirpath, d) for d in dirnames if d in BUILD_DIR_NAMES]
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
    return out


def dev_entries():
    entries = table_entries(DEV_CACHES)
    ps = subprocess.run(["ps", "axo", "command="], capture_output=True, text=True).stdout
    # npx downloads; packages behind running MCP servers stay
    busy = set(re.findall(r"/\.npm/_npx/([0-9a-f]+)/", ps))
    names = {re.sub(r"(.)@[^@/]*$", r"\1", m) for m in re.findall(r"npm exec (\S+)", ps)}
    npx = []
    for d in sorted(glob.glob(f"{HOME}/.npm/_npx/*")):
        if not os.path.isdir(d) or os.path.basename(d) in busy:
            continue
        try:
            with open(os.path.join(d, "package.json"), encoding="utf-8") as f:
                pkg = f.read()
        except OSError:
            pkg = ""
        if not any(f'"{n}"' in pkg for n in names):
            npx.append(d)
    if npx:
        entries.append({"key": "npx", "name": T("name.npx"), "paths": npx,
                        "bytes": sum(du_many(npx).values()), "blocked": None})
    # uv is cleaned by its own command, and only when nothing runs from its cache
    uv_dir = f"{HOME}/.cache/uv"
    if os.path.isdir(uv_dir):
        entries.append({"key": "uv", "name": "uv", "paths": [uv_dir], "bytes": du_bytes(uv_dir), "command": "uv",
                        "blocked": T("blocked.in_use") if "/.cache/uv/" in ps else None})
    dirs = build_dirs()
    next_running = bool(re.search(r"next dev|next-server", ps))
    for key, name, base in (("pycache", "__pycache__ (Python)", "__pycache__"),
                            ("next", T("name.next"), ".next")):
        ds = [d for d in dirs if os.path.basename(d) == base]
        if ds:
            entries.append({"key": key, "name": name, "paths": ds, "bytes": sum(du_many(ds).values()),
                            "blocked": T("blocked.next") if key == "next" and next_running else None})
    return entries


def newest_mtime(p):
    m = os.lstat(p).st_mtime
    if os.path.isdir(p) and not os.path.islink(p):
        for dp, _, fns in os.walk(p):
            for fn in fns:
                try:
                    m = max(m, os.lstat(os.path.join(dp, fn)).st_mtime)
                except OSError:
                    pass
    return m


def old_history_groups():
    """[(archive name, shown name, base, paths, gzip)]: Claude/Codex history older than session_days, not archived yet."""
    cutoff = time.time() - SESSION_DAYS * 86400
    stamp = datetime.fromtimestamp(cutoff).strftime("%Y-%m-%d")
    claimed = pending_sources()
    home_prefix = HOME.replace("/", "-")  # Claude Code names a project folder after its path, "/" -> "-"

    def unclaimed(p):
        return not under_any(nfc(p), claimed)

    groups = []
    proj_root = os.path.join(HOME, ".claude", "projects")
    for proj in sorted(os.listdir(proj_root)) if os.path.isdir(proj_root) else []:
        pdir = os.path.join(proj_root, proj)
        if not os.path.isdir(pdir):
            continue
        sessions = {}
        for e in os.listdir(pdir):
            m = UUID_RE.match(e)
            if m:
                sessions.setdefault(m.group(1), []).append(os.path.join(pdir, e))
        paths = []
        for _, ps in sorted(sessions.items()):
            if all(unclaimed(p) for p in ps) and max(newest_mtime(p) for p in ps) < cutoff:
                paths += sorted(ps)
        if paths:
            short = (proj[len(home_prefix):] if proj.startswith(home_prefix) else proj).strip("-") or "~"
            groups.append((f"claude-sessions-{proj.strip('-')[:80]}-upto-{stamp}", f"Claude · {short}",
                           proj_root, paths, True))
    croot = os.path.join(HOME, ".codex", "sessions")
    months = {}
    for day in sorted(glob.glob(os.path.join(croot, "[0-9]*", "[0-9]*", "[0-9]*"))):
        if os.path.isdir(day) and unclaimed(day) and newest_mtime(day) < cutoff:
            y, m = day.split("/")[-3:-1]
            months.setdefault(f"{y}-{m}", []).append(day)
    for ym, days in sorted(months.items()):
        groups.append((f"codex-sessions-{ym}-upto-{stamp}", f"Codex · {ym}", croot, days, True))
    gi = os.path.join(HOME, ".codex", "generated_images")
    old = [d for d in sorted(glob.glob(os.path.join(gi, "*")))
           if os.path.isdir(d) and unclaimed(d) and newest_mtime(d) < cutoff]
    if old:
        groups.append((f"codex-generated-images-upto-{stamp}", T("name.codex_images"), gi, old, False))
    return groups


def cloud_state():
    """(uploaded, pending): [(path, size)] of Mac-offload files that still have a local copy."""
    local = []
    for dirpath, _, filenames in os.walk(OFFLOAD):
        for fn in filenames:
            if fn.startswith("."):
                continue
            p = os.path.join(dirpath, fn)
            try:
                st = os.lstat(p)
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode) and not st.st_flags & SF_DATALESS:
                local.append((p, st.st_size))
    up = {r[5] for r in run_tool("status", [p for p, _ in local]) if len(r) >= 6 and r[1] == "true"}
    return [x for x in local if x[0] in up], [x for x in local if x[0] not in up]


def access_problems():
    """[(kind, shown path)] for iCloud Drive and watched folders that cannot be read.

    os.walk hides permission errors, so a folder blocked by macOS privacy would just look empty.
    """
    out = []
    if not os.path.isdir(ICLOUD):
        out.append(("icloud", T("what.icloud")))
    for path, what in [(f, display(f)) for f in FOLDERS] + [(ICLOUD, T("what.icloud"))]:
        try:
            os.listdir(path)
        except PermissionError:
            out.append(("access", what))
        except FileNotFoundError:
            if path != ICLOUD:
                out.append(("missing", what))
        except OSError:
            pass
    return out


def category(cid, entries, later=False, checked=True, size_known=True, detail=None, list_items=True):
    """One row of the app's list. `later`: the space of the whole row comes back later (after the
    upload to iCloud); a single entry can say the same with its own "later" key."""
    ok = [e for e in entries if not e.get("blocked")]
    size = sum(e["bytes"] for e in ok)
    later_bytes = sum(e["bytes"] for e in ok if later or e.get("later"))
    top = sorted(ok, key=lambda e: -e["bytes"])[:6] if list_items else []
    return {
        "id": cid, "title": T("title." + cid), "detail": detail or T("detail." + cid),
        "bytes": size if size_known else None, "later_bytes": later_bytes,
        "count": sum(e.get("count", 1) for e in ok),
        "checked": checked and (size > 0 or not size_known),
        "items": [{"name": e["name"], "bytes": e["bytes"]} for e in top if e["bytes"] > 0],
        "skipped": [{"name": e["name"], "reason": e["blocked"], "bytes": e["bytes"]}
                    for e in entries if e.get("blocked")],
    }


def offload_detail():
    if not FOLDERS:
        return T("detail.offload.nofolders")
    return T("detail.offload", mb=f"{CFG['min_size_mb']:g}", days=f"{CFG['idle_days']:g}")


def scan_data():
    free, total = disk_free()
    cats = []
    uploaded, pending = cloud_state()
    # macOS keeps the data of an evicted copy as a cache it can drop at once, so that space
    # shows up as free only when something needs it: count it as "later"
    ev = [{"name": os.path.basename(p), "bytes": s, "later": True} for p, s in uploaded]
    for rec in archive_records():
        if rec.get("finalized") or not rec.get("verified"):
            continue
        existing, why = finalizable(rec)
        if existing and not why:
            ev.append({"name": T("name.archive_source", label=rec["label"]),
                       "bytes": sum(du_many(existing).values()), "count": rec["file_count"]})
    cats.append(category("evict", ev))
    cats.append(category("app-caches", table_entries(APP_CACHES)))
    cats.append(category("dev-caches", dev_entries()))
    cands = scan_candidates()
    cats.append(category("offload", [{"name": display(p), "bytes": s} for p, s, _ in cands],
                         later=True, detail=offload_detail()))
    hist = [{"name": shown, "bytes": sum(du_many(paths).values()), "count": len(paths)}
            for _, shown, _, paths, _ in old_history_groups()]
    cats.append(category("sessions", hist, later=True, detail=T("detail.sessions", days=f"{CFG['session_days']:g}")))
    trash = os.path.join(HOME, ".Trash")
    try:
        n = len([x for x in os.listdir(trash) if x != ".DS_Store"])
        cats.append(category("trash", [{"name": T("name.trash"), "bytes": du_bytes(trash), "count": n}],
                             checked=False, list_items=False))
    except OSError:  # no Full Disk Access: Finder can still empty it, the size is just unknown
        cats.append(category("trash", [{"name": T("name.trash"), "bytes": 0}],
                             checked=False, size_known=False, list_items=False))
    warnings = [T("warn." + kind, what=what) for kind, what in access_problems()]
    now_bytes = sum((c["bytes"] or 0) - c["later_bytes"] for c in cats)
    log(f"button scan: {gb(now_bytes)} can be freed now, {len(cands)} files to offload, "
        f"{len(pending)} waiting for upload, warnings: {len(warnings)}")
    return {"free": free, "total": total, "pending_upload": sum(s for _, s in pending),
            "warnings": warnings, "folders": [display(f) for f in FOLDERS], "categories": cats}


def demo_data():
    """Made-up numbers with the real texts: for screenshots and for trying the app without touching the disk."""
    g = 1_000_000_000

    def e(name, size, **extra):
        return dict({"name": name, "bytes": int(size * g)}, **extra)

    cats = [
        category("evict", [e("product-demo-final.mov", 3.1, later=True), e("brand-assets-2025.zip", 2.4, later=True),
                           e("podcast-episode-12.wav", 1.2, later=True), e("keynote-recording.mp4", 0.9, later=True),
                           e(T("name.archive_source", label="old-website"), 4.8, count=5120)]),
        category("app-caches", [e("Google Chrome", 2.9), e("Firefox", 1.7), e("Adobe", 1.1),
                                e(T("name.updaters"), 0.6), e("Brave", 2.1, blocked=T("blocked.app"))]),
        category("dev-caches", [e("uv", 6.2), e("npm", 3.1), e(T("name.npx"), 2.4), e("Homebrew", 1.3),
                                e("pip", 0.9), e(T("name.next"), 0.7)]),
        category("offload", [e("~/Projects/launch/teaser-4k.mov", 2.8), e("~/Projects/shop/photos-raw.zip", 2.1),
                             e("~/Projects/brand/logo-pack.psd", 1.4), e("~/Projects/podcast/ep-13-mix.wav", 1.1),
                             e("~/Projects/shop/catalogue.pdf", 0.4, count=34)], later=True,
                 detail=T("detail.offload", mb="10", days="5")),
        category("sessions", [e("Claude · Projects-shop", 1.9, count=41), e("Codex · 2026-10", 1.5, count=30)],
                 later=True, detail=T("detail.sessions", days="14")),
        category("trash", [e(T("name.trash"), 2.2, count=12)], checked=False, list_items=False),
    ]
    return {"free": int(61.3 * g), "total": int(494.4 * g), "pending_upload": int(4.2 * g),
            "warnings": [], "folders": ["~/Projects"], "categories": cats}


def demo_apply(ids):
    """The events a real run would print, with made-up numbers. Touches nothing."""
    g = 1_000_000_000
    sample = {
        "evict": (int(4.8 * g), T("note.evicted", n=4, size=fmt_size(int(7.6 * g)))),
        "app-caches": (int(6.3 * g), T("note.skipped", names="Brave")),
        "dev-caches": (int(14.6 * g), ""),
        "trash": (int(2.2 * g), ""),
        "offload": (0, T("note.offloaded", n=38, size=fmt_size(int(7.8 * g)))),
        "sessions": (0, T("note.archived", n=2, size=fmt_size(int(3.4 * g)))),
    }
    free_before = int(61.3 * g)
    freed = 0
    for cid in APPLY_ORDER:
        if cid in ids:
            emit({"event": "start", "id": cid, "title": T("title." + cid)})
            emit({"event": "done", "id": cid, "freed": sample[cid][0], "note": sample[cid][1]})
            freed += sample[cid][0]
    emit({"event": "finished", "free_before": free_before, "free_after": free_before + freed,
          "pending_upload": int(12.0 * g)})


# Each handler does the work and returns a note for the app. How much space it freed is measured
# by apply_json from the disk itself: sizes of removed things overstate it (data shared between
# copies, and copies evicted to iCloud, which macOS keeps as a cache until the space is needed).

def apply_caches(entries, only):
    skipped = []
    for e in entries:
        if only and e["key"] not in only:
            continue
        if e.get("blocked"):
            skipped.append(e["name"])
            continue
        uv = shutil.which("uv") or os.path.join(HOME, ".local", "bin", "uv")
        if e.get("command") == "uv" and os.path.exists(uv):
            subprocess.run([uv, "cache", "clean"], capture_output=True, env=dict(os.environ, UV_LOCK_TIMEOUT="20"))
            continue
        for p in e["paths"]:
            safe_remove(p)
    return T("note.skipped", names=", ".join(skipped)) if skipped else ""


def apply_evict(_only):
    fin = finalize(all_archives=True)
    ev = evict(manual=True)
    notes = []
    if ev["files"]:
        notes.append(T("note.evicted", n=ev["files"], size=fmt_size(ev["freed"])))
    waiting = fin["waiting"] + ev["waiting"]
    if waiting:
        notes.append(T("note.uploading", n=waiting))
    return " · ".join(notes)


def apply_offload(_only):
    r = offload()
    return T("note.offloaded", n=r["moved"], size=fmt_size(r["bytes"]))


def apply_sessions(_only):
    made = size = 0
    for name, shown, base, paths, gz in old_history_groups():
        emit({"event": "progress", "id": "sessions", "message": shown})
        try:
            rec = make_archive(paths, base, name, gz=gz, auto_delete=True, label=name)
        except SystemExit as e:
            log(f"button sessions: {name}: {e}")
            continue
        if rec:
            made += 1
            size += rec["bytes"]
    return T("note.archived", n=made, size=fmt_size(size))


def apply_trash(_only):
    r = subprocess.run(["osascript", "-e", 'tell application "Finder" to empty trash'], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip() or T("err.trash"))
    return ""


def settled_free():
    """Free space once the file system has caught up with the deletions (it lags by a moment)."""
    last = disk_free()[0]
    for _ in range(8):
        time.sleep(0.5)
        now = disk_free()[0]
        if now == last:
            break
        last = now
    return last


def apply_json(ids):
    wanted = {}
    for raw in ids:
        cid, _, key = raw.partition("/")
        if cid not in APPLY_ORDER:
            emit({"event": "error", "id": cid, "message": T("err.unknown")})
        elif not key:
            wanted[cid] = None
        elif wanted.get(cid, set()) is not None:
            wanted.setdefault(cid, set()).add(key)
    handlers = {
        "evict": apply_evict,
        "app-caches": lambda only: apply_caches(table_entries(APP_CACHES), only),
        "dev-caches": lambda only: apply_caches(dev_entries(), only),
        "trash": apply_trash,
        "offload": apply_offload,
        "sessions": apply_sessions,
    }
    free_before = free_now = disk_free()[0]
    for cid in APPLY_ORDER:
        if cid not in wanted:
            continue
        emit({"event": "start", "id": cid, "title": T("title." + cid)})
        try:
            note = handlers[cid](wanted[cid])
            before, free_now = free_now, settled_free()
            freed = max(0, free_now - before)   # what the disk really gained during this step
            log(f"button {cid}: free space grew by {gb(freed)}")
            emit({"event": "done", "id": cid, "freed": freed, "note": note})
        except Exception as e:
            free_now = disk_free()[0]
            log(f"button {cid}: ERROR {e!r}")
            emit({"event": "error", "id": cid, "message": str(e)})
    emit({"event": "finished", "free_before": free_before, "free_after": free_now,
          "pending_upload": sum(s for _, s in cloud_state()[1])})


def main():
    global QUIET, LANG
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--lang", choices=["en", "ru"])
    ap.add_argument("--scan-json", action="store_true")
    ap.add_argument("--demo", action="store_true")
    ap.add_argument("--apply-json", nargs="+", metavar="ID")
    ap.add_argument("--check-delete", metavar="PATH")
    ap.add_argument("--show-config", action="store_true")
    ap.add_argument("--add-folder", metavar="PATH")
    ap.add_argument("--remove-folder", metavar="PATH")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--offload-only", action="store_true")
    ap.add_argument("--evict-only", action="store_true")
    ap.add_argument("--restore")
    ap.add_argument("--archive-dir")
    ap.add_argument("--archive", nargs="+")
    ap.add_argument("--base")
    ap.add_argument("--name")
    ap.add_argument("--gzip", action="store_true")
    ap.add_argument("--finalize-all", action="store_true")
    ap.add_argument("--status", action="store_true")
    a = ap.parse_args()
    LANG = a.lang or detect_lang()

    if a.status:
        return status()
    if a.dry_run:
        return offload(dry_run=True, limit=a.limit)
    if a.check_delete:
        print("allowed" if allowed_delete(a.check_delete) else "refused")
        return
    if a.add_folder or a.remove_folder:
        add_folder(a.add_folder) if a.add_folder else remove_folder(a.remove_folder)
        print(json.dumps(load_config(), ensure_ascii=False))
        return
    if a.show_config:
        emit(config_json())
        return
    if a.scan_json:
        QUIET = True
        emit(demo_data() if a.demo else scan_data())
        return
    if a.apply_json and a.demo:
        demo_apply(a.apply_json)
        return
    QUIET = bool(a.apply_json)

    os.makedirs(STATE, exist_ok=True)
    lock = open(os.path.join(STATE, "lock"), "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        log("another run is in progress, exiting")
        if a.apply_json:
            emit({"event": "error", "id": "", "message": T("err.busy")})
        return

    if a.apply_json:
        apply_json(a.apply_json)
    elif a.restore:
        restore(a.restore)
    elif a.archive_dir:
        d = os.path.abspath(a.archive_dir.rstrip("/"))
        make_archive([d], os.path.dirname(d), f"{os.path.basename(d)}-{datetime.now():%Y-%m-%d}",
                     gz=a.gzip, auto_delete=True, label=display(d))
    elif a.archive:
        if not (a.base and a.name):
            raise SystemExit(T("err.archive_args"))
        make_archive(a.archive, a.base, a.name, gz=a.gzip, auto_delete=False, label=a.name)
    elif a.finalize_all:
        finalize(all_archives=True)
    elif a.offload_only:
        offload(limit=a.limit)
    elif a.evict_only:
        evict()
    else:
        for kind, what in access_problems():
            log(f"daily pass: cannot use {what} ({kind}). Open Free Space once and allow access.")
        offload()
        evict()
        finalize(all_archives=False)


if __name__ == "__main__":
    sys.exit(main())
