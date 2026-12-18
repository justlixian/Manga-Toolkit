# Manga Toolkit

A Windows desktop app for tidying a manga library of `.cbz` files. One window, five screens, one shared
parent folder. Built with Python and PySide6.

| Screen | What it does |
| --- | --- |
| **Rename & Merge** | Renames chapter files to `Chapter N.cbz` and merges chapters that were split into parts. Has a dry-run preview and rolls a merge back if it is cancelled. |
| **Find Missing** | Scans each series folder and reports chapter numbers that are missing. |
| **Covers** | Finds series that lack a cover and downloads covers from MangaDex into each series' `Covers` folder. |
| **Editor** | Opens `.cbz` files as a page grid: delete, edit, reorder pages, undo, and save back. |
| **Metadata** | Looks up series info in a local Mangabaka dump and writes `ComicInfo.xml` into each `.cbz`. Saved series and aliases, auto-matching, import and undo. |

Light and dark themes, and the window position, size and settings are remembered between runs.

## Download

Grab `MangaToolkit.exe` from the [Releases](../../releases) page, or from the latest successful run under
the **Actions** tab (artifact `MangaToolkit-windows`). No install is needed.

**Windows SmartScreen:** the exe is not code-signed, so Windows may show "Windows protected your PC" the
first time. Click **More info**, then **Run anyway**. You can also build the exe yourself from source
(below) and compare it to the one on the Releases page.

## Run from source

Needs Python 3.10 or newer.

```bash
pip install -r requirements.txt
python main.py
```

Dependencies are pinned to exact versions. Dependabot opens a pull request for each update, and the
build and tests run on it before you merge.

## Build the exe

On Windows, double-click `build.bat`, or run:

```bash
pip install -r requirements-dev.txt
build.bat
```

The result is `dist\MangaToolkit.exe`. For AVIF image support in the Editor, also install
`pillow-avif-plugin` before building. `build.bat` picks it up automatically.

GitHub Actions builds the exe on every push and pull request (see `.github/workflows/build.yml`).
Pushing a tag such as `v1.0.0` also attaches it to a GitHub release.

## Releasing

The version lives in one file, `version.py`. It is shown in the window title and the workflow names the
release after the tag.

1. Change `__version__` in `version.py` and commit.
2. Tag that commit and push the tag:

```bash
git tag v1.0.1
git push origin v1.0.1
```

The build fails if the tag doesn't match `version.py`, so the two can't drift apart.

## Using the Metadata screen

The Metadata screen searches a local `series.jsonl` dump of Mangabaka. Download it yourself and put it in
the same folder as the exe (or the scripts). The first start builds an index from it, which can take a
while for a large file. After that the index loads from `series_index.cache`.

Typical flow:

1. **Open folder** (or drag `.cbz` files and folders onto the window).
2. Type the series title and press **Fetch metadata**, then pick the right match.
3. **Do all** fills volume, chapter, title and page count from the file names and saves the series.
4. **Insert into CBZs** writes `ComicInfo.xml`. **Undo last write** restores the previous one.

Choose "Different per file" if the folder holds several series.

## Safe writes

Every screen that changes a `.cbz` (Editor save, Metadata insert and undo, Rename & Merge) builds the new
archive in a hidden temp file next to the original, checks it, and only then swaps it in. The original is
left untouched if the disk is full, the file is open in another program, the app crashes, or the new
archive doesn't pass the check. The shared code is in `safezip.py` and covered by `tests/`.

Run the tests with:

```bash
pip install -r requirements-dev.txt
python -m pytest
```

## Files the app creates

Everything lives next to the exe. If that folder is read-only, `%APPDATA%\MangaToolkit` is used instead.

| File | Purpose |
| --- | --- |
| `config.json` | Settings for every screen |
| `series.jsonl` | The Mangabaka dump (you provide it) |
| `series_index.cache` | Index built from the dump |
| `series.db` | Saved series and their aliases |
| `undo_last.json` | What "Undo last write" restores |
| `cbz_metadata.log`, `error.log` | Logs |

## Project layout

```
main.py          entry point
app.py           main window and screen switcher
settings.py      paths and config.json
version.py       the app version
theme.py         Material You colours and stylesheet
chapterlib.py    rename / merge / missing-chapter logic
mangadex.py      MangaDex cover lookup and download
tabs/            Rename & Merge, Find Missing, Covers screens
editor/          Editor screen (page grid, imaging, panels)
cbzmeta/         Metadata screen (dump index, matching, ComicInfo.xml)
safezip.py       verified, atomic .cbz writes shared by all screens
tests/           pytest tests
ui/              shared widgets and icons
```

## License

[MIT](LICENSE)
