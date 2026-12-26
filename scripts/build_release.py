#!/usr/bin/env python3
"""Build multi_wan_pack release archive and versions.json for Ghost Downloader 3."""
from __future__ import annotations

import argparse
import hashlib
import json
import tomllib
import zipfile
from pathlib import Path

PACK_ID = "multi_wan_pack"
DEFAULT_REPO = "SaKuraSamui/Ghost-Downloader-MultiWAN"
PACK_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DIST_DIR = PACK_ROOT / "dist"

EXCLUDE_DIRS = {
    "docs",
    "scripts",
    "dist",
    "__pycache__",
    ".git",
    ".github",
    ".venv",
    ".pytest_cache",
}
EXCLUDE_FILES = {
    "README.md",
    "versions.json",
    ".gitignore",
    ".DS_Store",
    "Thumbs.db",
}
EXCLUDE_SUFFIXES = {".pyc", ".pyo", ".qrc"}


def sha256File(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def readPackManifest(packDir: Path) -> tuple[str, str]:
    manifestPath = packDir / "manifest.toml"
    if not manifestPath.is_file():
        raise FileNotFoundError(f"manifest.toml not found in {packDir}")
    data = tomllib.loads(manifestPath.read_text(encoding="utf-8"))
    packTbl = data.get("pack") if isinstance(data.get("pack"), dict) else data
    version = str(packTbl.get("version") or "").strip().lstrip("vV")
    gdMinVersion = str(packTbl.get("gdMinVersion") or "4.6.0").strip()
    if not version:
        raise ValueError(f"Missing pack.version in {manifestPath}")
    return version, gdMinVersion


def readReleaseNotes(packDir: Path, version: str) -> str:
    notesPath = packDir / "docs" / f"RELEASE_v{version}.md"
    if notesPath.is_file():
        return notesPath.read_text(encoding="utf-8").strip()
    return ""


def shouldInclude(relPath: Path) -> bool:
    if any(part in EXCLUDE_DIRS for part in relPath.parts[:-1]):
        return False
    if relPath.name in EXCLUDE_FILES:
        return False
    if relPath.suffix.lower() in EXCLUDE_SUFFIXES:
        return False
    return True


def buildReleaseArchive(packDir: Path, outputZip: Path) -> tuple[Path, int]:
    if not packDir.is_dir():
        raise FileNotFoundError(f"Pack directory not found: {packDir}")
    if not (packDir / "manifest.toml").is_file() or not (packDir / "pack.py").is_file():
        raise FileNotFoundError(f"manifest.toml or pack.py not found in {packDir}")

    outputZip.parent.mkdir(parents=True, exist_ok=True)
    fileCount = 0
    with zipfile.ZipFile(outputZip, "w", zipfile.ZIP_DEFLATED) as zf:
        for filePath in sorted(packDir.rglob("*")):
            if not filePath.is_file():
                continue
            rel = filePath.relative_to(packDir)
            if not shouldInclude(rel):
                continue
            zf.write(filePath, rel.as_posix())
            fileCount += 1

    return outputZip, fileCount


def buildVersionsPayload(
    *,
    repo: str,
    version: str,
    gdMinVersion: str,
    releaseTag: str,
    zipPath: Path,
    changelog: str = "",
) -> dict[str, object]:
    fileName = zipPath.name
    baseDownloadUrl = f"https://github.com/{repo}/releases/download/{releaseTag}"
    packEntry: dict[str, object] = {
        "id": PACK_ID,
        "version": version,
        "gdMinVersion": gdMinVersion,
        "file": fileName,
        "filename": fileName,
        "url": f"{baseDownloadUrl}/{fileName}",
        "releaseUrl": f"https://github.com/{repo}/releases/tag/{releaseTag}",
        "sha256": sha256File(zipPath),
        "size": zipPath.stat().st_size,
    }
    if changelog:
        packEntry["changelog"] = changelog

    return {
        "schemaVersion": 1,
        "repo": repo,
        "packs": {
            PACK_ID: packEntry,
        },
    }


def buildRelease(
    *,
    packDir: Path = PACK_ROOT,
    distDir: Path = DEFAULT_DIST_DIR,
    repo: str = DEFAULT_REPO,
    version: str | None = None,
    releaseTag: str | None = None,
) -> tuple[Path, Path]:
    manifestVersion, gdMinVersion = readPackManifest(packDir)
    finalVersion = (version or manifestVersion).strip().lstrip("vV")
    finalTag = (releaseTag or f"v{finalVersion}").strip()

    zipName = f"{PACK_ID}-{finalVersion}.zip"
    zipPath = distDir / zipName
    builtZip, fileCount = buildReleaseArchive(packDir, zipPath)

    changelog = readReleaseNotes(packDir, finalVersion)
    payload = buildVersionsPayload(
        repo=repo,
        version=finalVersion,
        gdMinVersion=gdMinVersion,
        releaseTag=finalTag,
        zipPath=builtZip,
        changelog=changelog,
    )
    versionsPath = distDir / "versions.json"
    versionsPath.write_bytes((json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))

    packMeta = payload["packs"][PACK_ID]
    print(
        f"[build_release] Built {builtZip} ({fileCount} files, {packMeta['size']} bytes, "
        f"sha256={str(packMeta['sha256'])[:12]}...)"
    )
    print(f"[build_release] Wrote {versionsPath} (repo={repo}, tag={finalTag}, version={finalVersion})")
    return builtZip, versionsPath


def main() -> None:
    parser = argparse.ArgumentParser(description="打包 multi_wan_pack 发布压缩包并生成 versions.json")
    parser.add_argument("--pack-dir", default=str(PACK_ROOT), help="功能包根目录")
    parser.add_argument("--dist-dir", default=str(DEFAULT_DIST_DIR), help="产物输出目录（默认 dist/）")
    parser.add_argument("--repo", default=DEFAULT_REPO, help="GitHub 仓库 owner/name")
    parser.add_argument("--version", default=None, help="覆盖版本号（默认读取 manifest.toml）")
    parser.add_argument("--tag", default=None, help="Release tag（默认 v<version>）")
    args = parser.parse_args()

    buildRelease(
        packDir=Path(args.pack_dir).expanduser().resolve(),
        distDir=Path(args.dist_dir).expanduser().resolve(),
        repo=args.repo,
        version=args.version,
        releaseTag=args.tag,
    )


if __name__ == "__main__":
    main()
