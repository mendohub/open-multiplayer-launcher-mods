"""Publishes a new version of each pack when a mod that it has inside gets one.

A pack is a mod with `"pack": true` in its `mod.json`. It has another mod
inside when it has all the files of its `detect`, like the launcher does it.
Only the files of the mods that were published after the pack are changed.
"""

import argparse
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

API = os.environ.get("GITHUB_API_URL", "https://api.github.com")
REPOSITORY = os.environ.get("GITHUB_REPOSITORY", "mendohub/open-multiplayer-launcher-mods")
NOTES = ("Actualiza", "Updates")


def fetch(url, token=None):
    request = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json"})
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(request, timeout=120) as response:
        return response.read()


class Mod:
    """A release: its tag is the identifier of the mod and its version."""

    def __init__(self, release):
        self.tag = release["tag_name"]
        # The version starts at the first number that follows a hyphen.
        found = re.fullmatch(r"([a-z0-9-]+?)-(\d.*)", self.tag)
        self.id, self.version = found.groups() if found else (None, None)
        self.date = release["published_at"] or ""
        self.assets = release["assets"]
        self._info = self._files = None

    def download(self, extensions):
        asset = next(a for a in self.assets if a["name"].lower().endswith(extensions))
        content = fetch(asset["browser_download_url"])
        if asset["digest"] != "sha256:" + hashlib.sha256(content).hexdigest():
            sys.exit(f"{self.tag}: {asset['name']} is not the file that was uploaded")
        return asset["name"], content

    @property
    def info(self):
        if self._info is None:
            self._info = json.loads(self.download(("mod.json",))[1].decode("utf-8-sig"))
        return self._info

    @property
    def files(self):
        """By path in lower case, because Windows does not tell them apart."""
        if self._files is None:
            package = zipfile.ZipFile(io.BytesIO(self.download((".zip",))[1]))
            entries = [entry for entry in package.infolist() if not entry.is_dir()]
            self._files = {
                path_key(e.filename): (e.filename, e.date_time, package.read(e)) for e in entries
            }
        return self._files


def path_key(path):
    return path.replace("\\", "/").lower()


def all_releases():
    token, releases = os.environ.get("GH_TOKEN"), []
    while True:
        page = len(releases) // 100 + 1
        url = f"{API}/repos/{REPOSITORY}/releases?per_page=100&page={page}"
        found = json.loads(fetch(url, token))
        releases += found
        if len(found) < 100:
            break
    mods = [Mod(r) for r in releases if not r["draft"] and not r["prerelease"]]
    return sorted((mod for mod in mods if mod.id), key=lambda mod: mod.date)


def next_version(version):
    """`2026.10.01` and `2026.10.01-2` are followed by `-2` and `-3`."""
    base, number = re.fullmatch(r"(.+?)(?:-(\d+))?", version).groups()
    return f"{base}-{int(number or 1) + 1}"


def update(pack, mods):
    """Returns the files, the `mod.json` and the new mods of the pack."""
    files, info, included, updated = dict(pack.files), json.loads(json.dumps(pack.info)), [], []
    for mod_id in dict.fromkeys(mod.id for mod in mods if mod.id != pack.id):
        versions = [mod for mod in mods if mod.id == mod_id]
        old = [mod for mod in versions if mod.date <= pack.date]
        # What was published first after the pack was not made from it.
        if not old:
            continue
        old, new = old[-1], versions[-1]
        detect = [path_key(path) for path in old.info.get("detect", [])]
        if detect and all(path in files for path in detect):
            included.append((old, new))

    for old, new in sorted(included, key=lambda versions: versions[1].date):
        if new is old:
            continue
        for field in ("requires", "variants", "samp"):
            if new.info.get(field) != old.info.get(field):
                sys.exit(f"{new.tag}: \"{field}\" changed, so {pack.id} has to be made by hand")
        for path, file in new.files.items():
            # The pack may leave out some files, which stay out. Two mods may
            # have the same one, so only the mod that changes it counts.
            is_new = path not in old.files
            if is_new or (path in files and file[2] != old.files[path][2]):
                files[path] = file
        others = [mod for _, mod in included if mod is not new]
        for path in old.files.keys() - new.files.keys():
            if not any(path in other.files for other in others):
                files.pop(path, None)
        kept, gone = new.info.get("keep", []), old.info.get("keep", [])
        keep = [path for path in info.get("keep", []) if path in kept or path not in gone]
        info["keep"] = keep + [path for path in kept if path not in gone and path not in keep]
        updated.append(new)
    return files, info, updated


def write(pack, files, info, updated, folder):
    version = next_version(pack.version)
    tag = f"{pack.id}-{version}"
    folder = folder / tag
    folder.mkdir(parents=True)
    cover_name, cover = pack.download((".png", ".jpg", ".jpeg"))
    (folder / cover_name).write_bytes(cover)
    text = json.dumps(info, ensure_ascii=False, indent=2) + "\n"
    (folder / "mod.json").write_text(text, encoding="utf-8", newline="\n")
    with zipfile.ZipFile(folder / f"{tag}.zip", "w") as package:
        for name, date, content in files.values():
            entry = zipfile.ZipInfo(name, date)
            entry.compress_type = zipfile.ZIP_DEFLATED
            package.writestr(entry, content, compresslevel=9)
    names = ", ".join(f"{mod.info['name']} {mod.version}" for mod in updated)
    notes = f"Autor / Author: {info.get('author', '')} - {info.get('website', '')}\n\n"
    notes += " / ".join(f"{text} {names}." for text in NOTES)
    return tag, f"{info['name']} {version}", notes, sorted(folder.iterdir())


def main():
    arguments = argparse.ArgumentParser(description=__doc__)
    arguments.add_argument("--publish", action="store_true", help="or only leave the files there")
    arguments.add_argument("--folder", type=Path, default=Path("packs"))
    arguments = arguments.parse_args()
    mods = all_releases()
    newest = {mod.id: mod for mod in mods}
    for pack in newest.values():
        if not pack.info.get("pack"):
            continue
        files, info, updated = update(pack, mods)
        if not updated:
            print(f"{pack.tag} is up to date")
            continue
        tag, title, notes, assets = write(pack, files, info, updated, arguments.folder)
        print(f"{tag}: {', '.join(mod.tag for mod in updated)}")
        if arguments.publish:
            command = ["gh", "release", "create", tag, "--repo", REPOSITORY, "--target", "main"]
            command += ["--title", title, "--notes", notes, *map(str, assets)]
            subprocess.run(command, check=True)


if __name__ == "__main__":
    main()
