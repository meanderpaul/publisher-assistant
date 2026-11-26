# Snap Store listing guide

## Field limits and rules

| Field | Rule |
|---|---|
| Title | Up to 40 characters. The friendly name, e.g. "Publisher Assistant". Avoid other companies' trademarks. |
| Summary | One line, up to 78 characters. What the app does, not what it is: "Edit videos with a simple timeline" beats "A video editor". No trailing period needed. |
| Description | Up to 4096 characters, plain text. Blank lines start paragraphs; lines starting with `* ` become bullets. |
| Categories | Up to two, from: art-and-design, books-and-reference, development, devices-and-iot, education, entertainment, finance, games, health-and-fitness, music-and-audio, news-and-weather, personalisation, photo-and-video, productivity, science, security, server-and-cloud, social, utilities. "featured" is set by the store team only. |
| Licence | SPDX expression, e.g. `GPL-3.0-or-later`, `MIT`, `Apache-2.0`, `GPL-3.0-or-later OR MIT`, or `Proprietary`. Take it from the project's LICENSE file; don't guess. |
| Website, contact | https:// links; contact may be an email address. |
| Source code, issues, donation | https:// links. These live in snapcraft.yaml under `links:` and are set on the next upload; the draft keeps them and `export_snapcraft_yaml` outputs them. |
| Keywords | A few search terms people would type, not repeats of the title. |
| Visibility | public, unlisted (link only) or private (you and collaborators). Changing it is done in Publisher Assistant. |

## Writing a good description

Structure:

1. **Opening paragraph (1–2 sentences):** what it does and who it's for, in plain words.
2. **Feature bullets (3–7):** each starts with a verb or a benefit ("Trim and split clips with one click"). Concrete over vague.
3. **Optional short paragraph:** requirements, how to get started, or what makes it different.
4. **Optional closing:** where to report problems or get help.

Style:

- Write for the people who will install it. For apps aimed at people new to Linux, avoid jargon ("packages", "daemons") or explain it.
- No marketing superlatives ("best", "revolutionary"), no ALL CAPS, no emoji walls.
- Don't paste the README's install instructions; snaps install with one click.
- Don't claim features, platforms or affiliations the project doesn't have. Add "Not affiliated with X" when the name references another product.

## Images

| Type | Rules |
|---|---|
| Icon | Square PNG, JPEG or SVG, 40×40 to 512×512 (256×256 looks best), up to 256 KB. Transparent background, readable at small sizes. |
| Banner | 3:1 ratio, 720×240 to 4320×1440 (e.g. 1440×480), up to 2 MB, PNG or JPEG. Optional; shown at the top of the store page. Keep text minimal. |
| Screenshots | Up to 5, PNG/JPEG/GIF, 480×480 to 3840×2160, up to 2 MB each. Real app windows, the most useful screen first. Draft screenshots are added after any already in the store. |

Pass local absolute file paths (`icon_path`, `banner_path`, `screenshot_paths`). The store makes the final check when publishing.

## Packaging requirements (what `check_requirements` reports)

- **name**: lowercase letters, digits and single hyphens, must contain a letter, up to 40 characters, no leading/trailing hyphen.
- **version, summary, description**: required unless `adopt-info` provides them.
- **base**: required for apps; prefer `core24`. `core18`/`core20` are old.
- **grade: devel**: can only be released to Beta/Edge. Use `grade: stable` for Candidate/Stable.
- **confinement: classic**: needs store-team approval before release (request on forum.snapcraft.io, store-requests category, explaining why strict won't work). `devmode` is Beta/Edge only.
- **Desktop apps under strict confinement**: need display access, usually via `extensions: [gnome]` (or `kde-neon`) or plugs such as `wayland`, `x11`, `desktop`.
- **icon**: the path in snapcraft.yaml must exist.
- **links**: add `source-code` and `issues` so users can find the code and report problems.

Example of the top of a ready snapcraft.yaml:

```yaml
name: my-app
title: My App
base: core24
version: '1.2.0'
summary: Edit videos with a simple timeline
description: |
  My App is a simple video editor for people who just want to cut clips.

  * Trim and split clips with one click
  * Add music and titles
grade: stable
confinement: strict
license: GPL-3.0-or-later
icon: snap/gui/my-app.png
links:
  source-code:
    - https://github.com/you/my-app
  issues:
    - https://github.com/you/my-app/issues
```
