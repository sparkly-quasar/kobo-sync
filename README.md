# KoboSync

A small server for a Mac (or any always-on computer) that watches a folder of
ebooks and gets the ones you choose onto a Kobo over WiFi. You pick books and
upload new ones from a phone or laptop browser over Tailscale, or drop files
into the folder. The Kobo picks up your choices when you tap **Sync** on it,
the same way it gets books you buy from Kobo.

The page has three tabs, **Library**, **Add** and **Kobo**, plus **Settings**.

- **Library** lists every book in the folder with its cover, where it stands
  with the Kobo, and how far you have read (reported back by the Kobo). Tick
  books (or **Select all shown** after a search or filter) and press **Send to
  Kobo** or **Take off Kobo**; each book also has its own button.
- **Add** uploads EPUB, KEPUB and PDF files into the folder. With **Send to the
  Kobo at its next sync** ticked (the default), they go straight to the Kobo.
- **Kobo** sets the Kobo up, shows when it last synced, and lists its recent
  requests, for when something doesn't work.

## Choosing what goes to the Kobo

Only books you choose go to the Kobo. A book is in one of four states, shown
on the Library tab and as filters:

- **not on Kobo**: in the folder, not chosen.
- **goes at next sync**: chosen; it arrives the next time you tap Sync on
  the Kobo.
- **on Kobo**: the Kobo has it.
- **leaves at next sync**: taken off; the Kobo removes it at the next sync.
  Your reading position is kept, so sending it again later picks up where you
  were.

Books copied into the folder (Finder, Dropbox, anything) wait as **not on
Kobo** until you send them. If you would rather have every new book go
automatically, turn on **Send every new book in the folder to the Kobo** in
Settings. Removing a book on the Kobo itself (long-press > Remove) also
marks it **not on Kobo**.

## How the Kobo sync works

A Kobo reads the address of the Kobo store from one line in a settings file
on the device (`api_endpoint` in `.kobo/Kobo/Kobo eReader.conf`). KoboSync
asks you to point that line at this computer, once. After that, every time
the Kobo syncs it asks KoboSync for its library:

- KoboSync answers with the books you chose that are new or changed since
  the last sync, and with the ones you took off.
- Everything else the Kobo asks for (the store, your purchases, your Kobo
  account) is passed on to Kobo, so those keep working. This can be turned off
  in Settings, and then the Kobo only sees the books here.
- When you read a KEPUB, the Kobo reports your progress back; the Library tab
  shows it.

This is the same approach as calibre-web's Kobo sync. The Kobo's side of it is
not documented by Kobo, so a firmware update could in principle change it.

The Kobo connects to a second port (8767), separate from the web app (8766).
That port has to be reachable from your WiFi, so it listens on every
interface, but it only serves the Kobo's own endpoints, and only under a
random secret that is part of the address. The web app never appears on it.

### EPUB, KEPUB, PDF

- **EPUB** books are converted to **KEPUB** for the Kobo when
  [kepubify](https://pgaskin.net/kepubify/) is installed (`brew install kepubify`).
  KEPUB opens in the Kobo's own reader: faster page turns, reading statistics,
  and progress that syncs back. The file in your folder is not changed; the
  KEPUB copy lives in `~/.kobosync/kepub/`. Without kepubify, EPUBs go to the
  Kobo as they are. A book that fails to convert goes as EPUB, and the
  Library tab says why. Fixed-layout EPUBs (comics, picture books) are never
  converted.
- **KEPUB** files (`.kepub.epub`) go as they are.
- **PDF** can't go through the Kobo's sync. Open the address on the Kobo tab
  in the Kobo's web browser (More > Settings > Beta features) and tap the
  book to download it. That page lists every book, so it is also a way to get
  books onto the Kobo without the one-time setup. It has a search box (title,
  author, series or file name; accents don't matter) and can sort by title,
  author or newest first (the file's date in the folder), show only EPUBs or
  only PDFs, and shows 25 books a page. It is plain HTML with no JavaScript,
  so it works in the Kobo's browser. Bookmark it there.

## Install

Needs macOS with Python 3.10 or newer.

```sh
git clone https://github.com/sparkly-quasar/kobo-sync.git
cd kobo-sync
brew install kepubify   # optional, recommended
./install.sh            # dependencies, start at login, hourly auto-update
```

`install.sh` runs `setup.sh` (which creates `.venv` and installs fastapi,
uvicorn and Pillow) and then installs two launchd agents. To run KoboSync by
hand instead, use `./setup.sh` then `./run.sh`.

The first visit opens **Settings**. Choose your book folder with the folder
browser. Every EPUB, KEPUB and PDF in it and its subfolders becomes your
library, and uploads are saved into it. The choice is saved in `config.json`
next to the app; `config.example.json` shows every key.

## Set up the Kobo (once)

The Kobo and this computer need to be on the same WiFi.

**If the Kobo is plugged into the KoboSync computer by USB**, open the Kobo
tab and press **Set up this Kobo**. It changes the line for you, after
copying the settings file to `Kobo eReader.conf.kobosync-backup` next to it.
**Undo the setup** puts the Kobo store's address back.

**Otherwise**, plug the Kobo into any computer, open
`.kobo/Kobo/Kobo eReader.conf` (the `.kobo` folder is hidden; in Finder press
Cmd+Shift+.), and change the `api_endpoint=` line under
`[OneStoreServices]` to the one shown on the Kobo tab. It looks like:

```
api_endpoint=http://192.168.1.20:8767/kobo/<secret>
```

To undo it, set it back to `api_endpoint=https://storeapi.kobo.com`.

Then eject the Kobo and tap **Sync** on it.

The address in that line is this computer's address on your WiFi. If your
router gives the computer a different one later, the Kobo can't reach it
until you set it up again. Reserving the address for this computer in your
router's settings avoids that.

## Serving the web app over Tailscale

The web app listens on `127.0.0.1` only and refuses to start on `0.0.0.0`.
Put Tailscale in front of it:

```sh
tailscale serve --bg 8766
```

That gives an HTTPS address (`https://<machine>.<tailnet>.ts.net`) reachable
only from your tailnet. If CampMate runs on the same Mac, it is already on
8765; give KoboSync its own address with
`tailscale serve --bg --https=8443 8766` (then `https://<machine>.<tailnet>.ts.net:8443`).
The alternative is to set the web app address in Settings to one of this
computer's own addresses and skip `tailscale serve`.

There is no login. Anyone on your tailnet who can reach the address can use it.

### Start at login

`install.sh` sets this up (`com.kobosync`). Logs go to `kobosync.log` in the
app folder; every request from the Kobo is logged there (without the secret).
If the book folder comes up empty when run this way, macOS is blocking
access: give the `python3` inside `.venv/bin` Full Disk Access in System
Settings > Privacy & Security.

## Auto-update

`install.sh` also installs `com.kobosync.update`, which runs `update.sh` every
hour. It fetches the branch this folder has checked out and, if GitHub has
something newer, fast-forwards to it, reinstalls dependencies if
`requirements.txt` changed, and restarts KoboSync.

It does nothing when:

- a book is being uploaded, or the Kobo talked to KoboSync in the last 90
  seconds (it may be mid-sync or mid-download). It tries again next hour.
- this folder has local edits, or its history differs from GitHub's.
- GitHub can't be reached.

It rolls back to the version that was running when the new one fails to
import, or when, after the restart, it doesn't answer within 30 seconds.
`update.log` records each update, and Settings shows the running version. To
update right now, press **Check for updates now** in Settings (it follows the
same rules), or run `./update.sh` in this folder. `config.json` and the
library database are never touched by updates.

Updates follow the branch the folder has checked out. Install from `main`,
which only changes when a release is cut, and each release reaches the
server within the hour. The repo is public, so the server needs no GitHub
login to update. Don't edit files in the install folder: local edits stop
updates (by design, so nothing of yours is overwritten).

## Safety

- **Nothing is deleted.** **Remove** on the Library tab moves the file out of
  your folder into `~/.kobosync/set-aside/`. Empty that folder yourself.
- **Your book files are only read**, never changed. KEPUB copies, covers and
  the database live in `~/.kobosync/`.
- **Renaming or moving a book inside the folder** keeps it the same book on
  the Kobo, with its reading position. So does deleting a book and adding
  the same file back later.
- **The same file uploaded twice** is refused, with the name it already has.
- **Removed on the Kobo** (long-press > Remove) means KoboSync stops sending
  it. **Send to Kobo** on the Library tab sends it again.

## Development

```sh
.venv/bin/pip install pytest httpx
.venv/bin/python -m pytest
```

The tests build EPUBs on the fly and walk a fake Kobo through the sync
protocol: first sync, changes, removals, batches, reading state, KEPUB, the
Kobo store passthrough (against a fake store), the USB setup, and `update.sh`
against real git repositories (fast-forward, rollback, local edits).
