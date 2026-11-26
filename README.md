# Publisher Assistant

Publish apps to the Snap Store without the terminal. Part of the **Modern Ubuntu** project: friendly
desktop apps that replace command-line-only tasks.

Publisher Assistant is a GTK4/libadwaita front end for the Snap Store dashboard API and the `snapcraft`
CLI. It lets you:

- **Sign in** with your Ubuntu One account (2-step verification supported), or with credentials made
  by `snapcraft export-login`.
- **Manage releases:** see who gets which version on each channel (Stable, Candidate, Beta, Edge) and
  architecture, promote with one click, release any revision (roll back), do progressive roll-outs,
  use branches and tracks, and close channels.
- **Make new submissions** with a step-by-step wizard: build from a project folder (`snapcraft pack`)
  or pick a `.snap`, register the name (live availability check), upload with real progress, wait for
  the store's automatic review, and release to the channel you choose.
- **Build the full store listing page** with a live preview: title, summary, description, icon,
  banner, screenshots (reorder, add, remove), categories, website/contact, licence, keywords and
  visibility (public/unlisted/private). Source code, issue tracker and donation links are kept as a
  draft and exported into a ready-to-paste `snapcraft.yaml` block.
- **Show Terminal Commands** (menu toggle) shows the `snapcraft` command behind each action.
- **Use Sign-In with snapcraft** exports your sign-in for the `snapcraft` CLI or CI
  (`SNAPCRAFT_STORE_CREDENTIALS`).

## AI assistants (built in)

Publisher Assistant can let an AI assistant such as Claude help with your snaps. It's **off by default**:
turn it on with **Menu → Allow AI Assistants**, and it works only while the app is open. **Menu → AI
Assistants…** shows the status, what the assistant can do, recent activity, and the settings to add
to your AI app (with an **Add to Claude Desktop** button when Claude Desktop is installed).

| The assistant can | |
|---|---|
| Read your snaps, listings and which version is on each channel | yes |
| Check a project's `snapcraft.yaml`, a `.snap` file or a listing against store requirements | yes |
| Fill in listing drafts (text, categories, links, licence, keywords, icon, banner, screenshots) | yes: saved on your computer and shown on the **Store Listing** page with a banner to review, publish or discard |
| Publish a listing, release a version | only after you say yes in your chat with it |
| Register names, upload packages | no |

It uses the app's sign-in and never sees your password or sign-in token.

How it connects: while the switch is on, the app serves the tools on a private socket in your
runtime folder (`$XDG_RUNTIME_DIR/snap-publisher-ai.sock`, readable only by you). AI apps launch
`snap-publisher-mcp` (`publisher-assistant.mcp` in the snap version), a small MCP-over-stdio bridge that
passes each request to the running app. The store-listing guide the assistant follows is built in
(`snap_publisher/ai_guide.md`).

## Install

```sh
sudo apt install ./snap-publisher_1.0.0_all.deb
```

Needs Ubuntu 24.04 or newer (GTK 4.10+, libadwaita 1.4+). Recommended extras, installed automatically
with `apt` recommends: `gir1.2-secret-1` (keyring storage), `python3-pymacaroons`, `squashfs-tools`
(reads version info from `.snap` files). Building from a project folder needs
`sudo snap install snapcraft --classic`.

Run from source without installing:

```sh
./bin/snap-publisher
```

Set `SNAP_PUBLISHER_STAGING=1` to use the store's staging servers.

## How sign-in works and what is stored

1. The app asks the store for a sign-in token (a *macaroon*) with the same permissions `snapcraft`
   requests.
2. Your email, password and 2-step code go **only** to `login.ubuntu.com`, which confirms the token.
   The password is never saved.
3. The confirmed token is saved in your desktop keyring (GNOME Keyring/KWallet). If there's no
   keyring, it falls back to `~/.config/snap-publisher/credentials` with `0600` permissions, and the
   app tells you. Tokens expire after a year; the app refreshes them automatically.

The token format is the same as `snapcraft export-login`, so the two are interchangeable.

## Development

```sh
python3 -m unittest discover -s tests -t . -v   # 38 tests
sh build-deb.sh                                  # dist/snap-publisher_1.0.0_all.deb
snapcraft pack                                   # snap package (strict, gnome extension)
```

- `snap_publisher/store.py`: store API client (standard library only)
- `snap_publisher/macaroons.py`: macaroon handling (uses `pymacaroons` when installed, otherwise a
  small built-in v1 implementation)
- `snap_publisher/listing.py`: listing model, validation, image checks, `snapcraft.yaml` export
- `snap_publisher/builder.py`: wraps `snapcraft pack`, reads `.snap` files
- `snap_publisher/ui/`: GTK4/libadwaita pages
- `snap_publisher/mcp_server.py`, `ui/ai_access.py`: built-in AI connection, its switch and status
- `snap_publisher/drafts.py`, `requirements.py`, `ai_guide.md`: shared drafts, requirement checks, listing guide
- `tests/fakestore.py`: a fake Snap Store + Ubuntu One server used by the tests

## Status

v1.0.0. The backend is tested against a fake store server, and the UI logic is exercised with a
stand-in GTK layer. **Not yet run on a real desktop or against the live store.** See the checklist in
the project plan.

## Licence

GPL-3.0-or-later. Not affiliated with Canonical. Snap and Snapcraft are trademarks of Canonical Ltd.
