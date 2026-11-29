![Free Space icon](docs/icon.png)

# Free Space

**English** · [Русский](README.ru.md)

Free Space is a small macOS app that gives disk space back without making you delete your work.
You press one button, it shows what can go and how much each item weighs, you press a second
button, and the space is free.

It does this in four ways:

- **Moves large files you are not using to iCloud Drive** and leaves a link at the old place, so
  projects and scripts keep working. The file downloads by itself when something opens it.
- **Drops the local copies** of files that are already safely in iCloud.
- **Clears caches** that apps and developer tools rebuild on their own.
- **Packs old Claude Code and Codex sessions** into archives in iCloud.

The interface is in English and Russian and follows the language of your Mac.

![The list of what can be freed](docs/list-en.png)

## Contents

- [What it frees](#what-it-frees)
- [Why it is safe](#why-it-is-safe)
- [Requirements](#requirements)
- [Install](#install)
- [How to use it](#how-to-use-it)
- [The daily background pass](#the-daily-background-pass)
- [Getting files back](#getting-files-back)
- [Settings](#settings)
- [Command line](#command-line)
- [Limitations](#limitations)
- [Uninstall](#uninstall)
- [For developers](#for-developers)

## What it frees

| Item in the list | What happens | When the space comes back |
|---|---|---|
| **Already in iCloud** | Folders whose verified archive is uploaded are removed. Local copies of offloaded files that iCloud has finished uploading are released; the file stays in the cloud with a cloud icon. | Removed folders: right away. Released copies: when macOS needs the space |
| **App caches** | Temporary files of Brave, Firefox, Google Chrome, Telegram, Adobe apps, VS Code, Codex and ChatGPT, and leftover updater downloads. An app that is running is skipped. | Right away |
| **Developer caches** | Downloaded packages of npm, pip, Homebrew, uv, bun, electron and node-gyp, `npx` packages nothing is using, and `.next` and `__pycache__` folders inside the folders you watch. | Right away |
| **Large files → iCloud** | In the folders you chose, video, audio, archives, design files and PDFs of 10 MB or more that nobody opened or changed for 5 days move to `iCloud Drive/Mac-offload/`. A link stays at the old place. | After iCloud uploads them |
| **Old Claude and Codex sessions** | Session history older than 14 days is packed into `.tar.gz` archives in `iCloud Drive/Mac-offload/archives/`. | After iCloud uploads them |
| **Trash** | The Trash is emptied through Finder. Off by default. | Right away |

Every item has a checkbox, so you decide each time. “What's inside” shows the biggest entries
and anything that was skipped, with the reason.

![An item opened to show what is inside](docs/list-open-en.png)

## Why it is safe

- **Nothing changes until you press “Free up”.** The first button only looks.
- **A local copy is removed only after iCloud confirms the upload.** The app asks macOS whether
  the file is uploaded and uses the system's own “remove download” call. A file that is still
  uploading is left alone.
- **Moves are recorded.** Every moved file goes into a journal with its old and new place, and
  one command puts it back.
- **Archives are checked before the source is touched.** After packing, the archive is read
  back and its list of files and sizes is compared with the source. The source is removed only
  after the archive is uploaded, and only if the source has not changed since.
- **Cache cleaning has a whitelist.** It can delete only the cache folders from its own table,
  and only inside `~/Library/Caches`, `~/.cache`, `~/.npm`, VS Code's cache folders, and
  `.next` / `__pycache__` in watched folders. Any other path is refused. Browser profiles used
  by automation tools (Playwright, Puppeteer, chrome-devtools) are on a keep list.
- **Work in progress is skipped**: files tracked by git, files that are open, and anything in
  `node_modules`, `.venv`, `.git` and similar folders.
- **No network code and no telemetry.** The app talks to nothing. The upload is done by macOS's
  own iCloud Drive.

## Requirements

- **macOS 14 or later.** It is developed and tested on macOS 27 on Apple silicon. Older versions
  down to 14 pass the compiler's availability check but have not been run.
- **Xcode Command Line Tools**: `xcode-select --install`. They provide the Swift compiler and
  `/usr/bin/python3`. Xcode itself is not needed.
- **iCloud Drive turned on**, with enough free iCloud storage for what you want to move.

## Install

```bash
git clone https://github.com/darkedid89/free-space-mac.git
cd free-space-mac
./install.sh
```

The script builds the app from source, puts it in `/Applications/Free Space.app`, and schedules
a daily background pass. Building takes about a minute.

Options:

```bash
./install.sh --folder ~/Projects   # also start watching this folder for large idle files
./install.sh --time 09:30          # run the daily pass at this time instead of 12:40
./install.sh --no-agent            # the app only, without the daily pass
```

There is no ready-made download on purpose. The app is not signed with a paid Apple developer
certificate, and macOS blocks such apps when they come from the internet. An app built on your
own Mac runs without that block.

Run `./install.sh` again to update. Your settings and the journal are kept.

## How to use it

1. Open **Free Space** from Applications.
2. Press **Find what can be freed**. The scan takes 10 to 40 seconds.
3. Look through the list. Untick what you want to keep. Open **What's inside** to see details.
4. Press **Free up** and wait for the result: how much was freed and what is still uploading.

The first time, macOS asks for access to your folders and to iCloud Drive, and to Finder if you
tick the Trash. Allow these, otherwise parts of the list stay empty and the app says which
access is missing.

![The result screen](docs/done-en.png)

### Choosing folders

“Large files → iCloud” works only in folders you choose. Press **Folders…** and add them.
Good candidates are folders with finished exports, raw footage, design sources and downloaded
archives. A folder must be on the same disk as your home folder.

![The folders sheet](docs/folders-en.png)

### Good to know

- **Close an app to clear its cache.** Running apps are skipped and shown in orange.
- **“Freed later”** is space that comes back afterwards. Files moved to iCloud free their space
  once they are uploaded: open the app again then and press **Free up**. Copies that are already
  uploaded are released at once, but macOS keeps their data as a cache and hands the space over
  only when something needs it.
- **The app shows less free space than Finder.** The app counts what is free this second.
  Finder adds what macOS can clear on demand, including those released copies.
- **The Trash shows “size unknown”** unless the app has Full Disk Access
  (System Settings → Privacy & Security → Full Disk Access). It can still be emptied.

## The daily background pass

Once a day, at 12:40, a LaunchAgent runs the same engine without a window and does three things:

1. moves newly idle large files from your folders to iCloud;
2. removes the local copies of offloaded files that are uploaded and were not used for 5 days;
3. removes sessions and folders that were packed for removal, once their archive is uploaded.

It never touches caches or the Trash; those happen only when you press the button.

The log is `~/Library/Logs/icloud-offload.log`. To change the time, run
`./install.sh --time 09:30`. To live without the daily pass, run `./install.sh --no-agent` on a
fresh install, or remove `~/Library/LaunchAgents/io.github.darkedid89.freespace.offload.plist`
and log out.

## Getting files back

**One file.** Just open it: it downloads by itself. To keep it on the Mac permanently:

```bash
"/Applications/Free Space.app/Contents/Resources/icloud-offload.py" --restore ~/Projects/film/final.mov
```

The file returns to its old place and the link is gone. It will not be moved again for 5 days.

**Everything at a glance.** All moved files are in Finder under
iCloud Drive → `Mac-offload`, in the same folder structure they had.

**An archive.** Download it from `Mac-offload/archives` and unpack it where it came from:

```bash
tar -xzf claude-sessions-….tar.gz -C ~/.claude/projects
tar -xzf codex-sessions-2026-10-….tar.gz -C ~/.codex/sessions
```

## Settings

Settings live in `~/Library/Application Support/icloud-offload/config.json`:

```json
{
  "folders": ["~/Projects", "~/Movies/Exports"],
  "min_size_mb": 10,
  "idle_days": 5,
  "session_days": 14
}
```

| Key | Meaning | Default |
|---|---|---|
| `folders` | Folders to look in for large idle files | none |
| `min_size_mb` | Smallest file that is moved | 10 |
| `idle_days` | Days without being opened or changed before a file is moved, and before its local copy is removed | 5 |
| `session_days` | Age at which Claude Code and Codex sessions are archived | 14 |

File types that are moved: `mp4 mov m4v mkv webm avi`, `wav mp3 m4a aac aif aiff flac`,
`zip tar tgz gz 7z rar dmg`, `fig psd psb ai indd sketch`, `pdf`. Images and code are never
moved. The list is the `EXTS` set near the top of `engine/icloud-offload.py`; the cache tables
`APP_CACHES` and `DEV_CACHES` are in the same file.

## Command line

The engine is one Python file inside the app. A short alias helps:

```bash
alias offload='"/Applications/Free Space.app/Contents/Resources/icloud-offload.py"'
```

| Command | What it does |
|---|---|
| `offload --status` | How many files are offloaded, how much is cloud-only, and the archives |
| `offload --dry-run` | List what would be moved now, without moving |
| `offload --restore PATH` | Bring a file back to its old place |
| `offload --archive-dir DIR` | Pack a folder into an iCloud archive; the folder is removed after the upload |
| `offload --add-folder PATH` / `--remove-folder PATH` | Change the watched folders |
| `offload --show-config` | Print the settings |
| `offload --evict-only` | Remove local copies of what is uploaded and idle |
| `offload` | Run the daily pass now |

Add `--lang en` or `--lang ru` to choose the language of the output.

## Limitations

- **Links are not regular files.** A tool that lists only regular files (`find -type f`, or code
  that checks “is this a file” without following links) will not see an offloaded file. This is
  why images are never moved, and why you should not watch a folder whose build scripts scan
  for large media.
- **“Not used” is a guess.** It comes from the file's access and modification times, and macOS
  does not always update the access time when a file is only read. A file you read often may be
  moved anyway and will download again the next time you open it.
- **“Freed” is measured, not estimated.** After each step the app reads the free space from the
  disk, so the result can be smaller than the sizes in the list: copies released to iCloud do not
  count until macOS drops them, and two copies of a file that share their data free it only once.
- **The space returns at iCloud's speed.** Uploads often run at one or two megabytes per second,
  whatever your connection is. Thirty gigabytes can take hours; keep the Mac awake and on power.
- **Offline, cloud-only files cannot be opened.**
- **Archived sessions leave the resume lists** of Claude Code and Codex until you unpack them.
- **The cache list is fixed.** Apps outside the table are not cleaned.
- **The app is ad-hoc signed.** After every rebuild macOS asks for folder access again.

## Uninstall

```bash
./uninstall.sh
```

This removes the app and the daily pass. Your files are not touched: everything offloaded stays
in iCloud Drive and the links keep working. To have files back on the Mac first, restore them
before uninstalling. Settings and the journal remain in
`~/Library/Application Support/icloud-offload` until you delete that folder.

## For developers

```
engine/icloud-offload.py   the engine: scanning, moving, eviction, archives, cache cleaning, texts
engine/icloud-tool.swift   asks macOS whether a file is uploaded, and evicts it
app/FreeSpace.swift        the window (SwiftUI) and the --agent entry point
app/*.lproj                Russian texts and localized app name
tests/test_engine.py       engine tests
install.sh, uninstall.sh
```

The window calls the engine as a child process and reads JSON: `--scan-json` for the list and
`--apply-json ID…` for the work, one JSON line per event. Because the engine is a child of the
app, it runs under the app's privacy permissions.

Everything builds with the Command Line Tools alone. One consequence: the code does not use
`@State`. In recent SDKs it is a macro whose compiler plugin ships only with Xcode, so view
state lives in the model object.

The engine tests run in a throwaway home folder and replace iCloud with a stub, so they touch
nothing real:

```bash
/usr/bin/python3 tests/test_engine.py
```

Checks of the installed app that need no clicking:

```bash
APP="/Applications/Free Space.app/Contents/MacOS/FreeSpace"
"$APP" --selftest                      # scan and print the categories
"$APP" --selftest --demo               # the same with made-up numbers
"$APP" --apply-test dev-caches/pip     # run one entry through the same path as the button
"$APP" --snapshot /tmp/shots --demo    # draw the screens into PNG files
"$APP" -AppleLanguages "(ru)" --snapshot /tmp/shots --demo
```

To add a language, add a column to the `STR` table in the engine and an `xx.lproj` folder next
to `ru.lproj`.
