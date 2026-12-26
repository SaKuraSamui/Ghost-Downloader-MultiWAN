from __future__ import annotations

import asyncio
import json
import re
import shutil
import threading
import time
import tomllib
import zipfile
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from loguru import logger

from app.checksum import parseChecksum, toChecksum
from app.client import buildClient, fetchFile
from app.config.constants import VERSION as GD_VERSION
from app.config.paths import APP_DATA_DIR, FEATURES_DIR
from app.services.update_service import UpdateState
from app.signal import Signal
from app.sources import (
    Repo,
    fetchJson,
    fetchLatestRelease,
    fetchRawFile,
    fetchReleaseAsset,
)
from app.update import APP_REPO, isNewer, parseVersion

if TYPE_CHECKING:
    from .config import MultiWanConfig
    from .pack import MultiWanPack

PACK_NAME = "multi_wan_pack"
DEFAULT_UPDATE_REPO = "SaKuraSamui/Ghost-Downloader-MultiWAN"
DEFAULT_ARCHIVE_NAME = f"{PACK_NAME}.zip"
DEFAULT_RAW_PATH = f"dist/packs/{DEFAULT_ARCHIVE_NAME}"

SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
GITHUB_REPO_SHORTHAND_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
GITHUB_WEB_REPO_RE = re.compile(
    r"^https?://(?:www\.)?github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?$"
)


@dataclass(frozen=True)
class PackUpdateInfo:
    targetId: str = PACK_NAME
    currentVersion: str = ""
    latestVersion: str = ""
    state: UpdateState = UpdateState.IDLE
    progress: float = 0.0
    error: str = ""
    changelog: str = ""
    releaseUrl: str = ""
    downloadUrl: str = ""
    sha256: str = ""
    size: int = 0
    sourceKind: str = ""
    repoName: str = ""
    rawPath: str = ""
    releaseTag: str = ""
    assetName: str = ""


def readCurrentVersion(packDir: Path | None = None) -> str:
    """Read current plugin version dynamically from manifest.toml."""
    folder = packDir if packDir is not None else Path(__file__).resolve().parent
    manifestPath = folder / "manifest.toml"
    if not manifestPath.is_file():
        return "0.0.0"
    try:
        raw = tomllib.loads(manifestPath.read_text(encoding="utf-8"))
        version = str(raw.get("pack", {}).get("version") or "").strip()
        return version or "0.0.0"
    except Exception:
        return "0.0.0"


def normalizeSha256(raw: str) -> str:
    cleaned = str(raw or "").strip().lower()
    if cleaned.startswith("sha256:"):
        cleaned = cleaned[len("sha256:"):].strip()
    return cleaned if SHA256_HEX_RE.match(cleaned) else ""


def parseUpdateSource(rawSource: str) -> tuple[str, str]:
    """Classify user update source into (kind, normalizedValue).

    Returns one of:
    - ("repo", "owner/repo") -> GitHub repo (defaults to DEFAULT_UPDATE_REPO when blank;
      tries versions.json on main then falls back to releases/latest)
    - ("release_api", url) -> GitHub Releases API endpoint
    - ("json_url", url) -> Direct versions.json / pack manifest JSON URL
    """
    text = str(rawSource or "").strip()
    if not text:
        return "repo", DEFAULT_UPDATE_REPO
    if GITHUB_REPO_SHORTHAND_RE.match(text):
        return "repo", text
    webMatch = GITHUB_WEB_REPO_RE.match(text)
    if webMatch:
        return "repo", webMatch.group(1)
    lower = text.lower()
    if "api.github.com/repos/" in lower and "/releases" in lower:
        return "release_api", text
    if lower.startswith(("http://", "https://")):
        return "json_url", text
    return "invalid", text


def validateZipMember(member: zipfile.ZipInfo) -> str:
    name = member.filename.replace("\\", "/")
    if not name or name.startswith("/") or re.match(r"^[A-Za-z]:", name):
        raise ValueError(f"压缩包包含非法路径: {member.filename}")
    parts = [part for part in name.split("/") if part]
    if any(part == ".." for part in parts):
        raise ValueError(f"压缩包包含越界路径: {member.filename}")
    mode = (member.external_attr >> 16) & 0o170000
    if mode == 0o120000:
        raise ValueError(f"压缩包包含不安全的符号链接: {member.filename}")
    return name


def safeExtractPackZip(zipPath: Path, targetPendingDir: Path) -> None:
    """Validate and atomically stage pack zip into <pack>_pending for GD3 installPendingPacks."""
    stagingTmp = targetPendingDir.with_name(f"{targetPendingDir.name}.tmp")
    if stagingTmp.exists():
        shutil.rmtree(stagingTmp, ignore_errors=True)
    stagingTmp.mkdir(parents=True, exist_ok=True)
    rootResolved = stagingTmp.resolve()

    try:
        with zipfile.ZipFile(zipPath, "r") as zf:
            members = zf.infolist()
            if not members:
                raise ValueError("更新包为空")

            normalized: list[tuple[zipfile.ZipInfo, str]] = []
            for member in members:
                normName = validateZipMember(member)
                normalized.append((member, normName))

            # Unwrap single top-level directory (e.g. multi_wan_pack/manifest.toml)
            topDirs = {name.split("/", 1)[0] for _, name in normalized if name}
            hasRootManifest = any(name == "manifest.toml" for _, name in normalized)
            stripPrefix = ""
            if not hasRootManifest and len(topDirs) == 1:
                onlyTop = next(iter(topDirs))
                if any(name == f"{onlyTop}/manifest.toml" for _, name in normalized):
                    stripPrefix = f"{onlyTop}/"

            for member, normName in normalized:
                relName = normName[len(stripPrefix):] if stripPrefix and normName.startswith(stripPrefix) else normName
                if not relName or relName == "/":
                    continue
                dest = (stagingTmp / relName).resolve()
                if not dest.is_relative_to(rootResolved):
                    raise ValueError(f"压缩包路径逃逸: {member.filename}")
                if member.is_dir() or relName.endswith("/"):
                    dest.mkdir(parents=True, exist_ok=True)
                else:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(member, "r") as src, dest.open("wb") as dst:
                        shutil.copyfileobj(src, dst, length=65536)

        if not (stagingTmp / "manifest.toml").is_file() or not (stagingTmp / "pack.py").is_file():
            raise ValueError("更新包缺少 manifest.toml 或 pack.py")

        if targetPendingDir.exists():
            shutil.rmtree(targetPendingDir)
        stagingTmp.rename(targetPendingDir)
    except Exception:
        shutil.rmtree(stagingTmp, ignore_errors=True)
        raise


def matchPackAsset(assets: list[Any]) -> Any | None:
    """Pick the best matching multi_wan_pack archive asset from a release asset list."""
    for asset in assets:
        name = str(getattr(asset, "name", "") or (asset.get("name", "") if isinstance(asset, dict) else ""))
        if name.lower() == DEFAULT_ARCHIVE_NAME:
            return asset
    for asset in assets:
        name = str(getattr(asset, "name", "") or (asset.get("name", "") if isinstance(asset, dict) else ""))
        lower = name.lower()
        if lower.startswith(PACK_NAME) and lower.endswith(".zip"):
            return asset
    return None


def parsePackMetaFromVersions(
    data: dict[str, Any],
    *,
    repoName: str = "",
    defaultReleaseUrl: str = "",
) -> dict[str, Any] | None:
    """Extract multi_wan_pack metadata from GD3 versions.json or standalone pack JSON."""
    if not isinstance(data, dict):
        return None

    packEntry: dict[str, Any] | None = None
    packs = data.get("packs")
    if isinstance(packs, dict) and isinstance(packs.get(PACK_NAME), dict):
        packEntry = packs[PACK_NAME]
    elif data.get("version") and (data.get("name") in (None, "", PACK_NAME)):
        packEntry = data

    if not isinstance(packEntry, dict):
        return None

    version = str(packEntry.get("version") or "").strip().lstrip("vV")
    if not version:
        return None

    fileName = str(packEntry.get("file") or DEFAULT_ARCHIVE_NAME).strip()
    rawUrl = str(packEntry.get("url") or packEntry.get("downloadUrl") or "").strip()
    releaseUrl = str(packEntry.get("releaseUrl") or defaultReleaseUrl).strip()
    changelog = str(packEntry.get("changelog") or packEntry.get("notes") or "").strip()
    gdMinVersion = str(packEntry.get("gdMinVersion") or "").strip()
    sha256 = normalizeSha256(str(packEntry.get("sha256") or ""))
    size = int(packEntry.get("size") or 0)

    if rawUrl:
        sourceKind = "url"
        rawPath = ""
    else:
        sourceKind = "raw"
        rawPath = str(packEntry.get("rawPath") or f"dist/packs/{fileName}").strip()

    return {
        "version": version,
        "sha256": sha256,
        "size": size,
        "gdMinVersion": gdMinVersion,
        "changelog": changelog,
        "releaseUrl": releaseUrl,
        "downloadUrl": rawUrl,
        "sourceKind": sourceKind,
        "repoName": repoName,
        "rawPath": rawPath,
        "releaseTag": "",
        "assetName": fileName,
    }


async def fetchJsonUrl(url: str) -> dict[str, Any]:
    """Fetch JSON over HTTPS/HTTP via GD3's wreq Client with strict TLS verification."""
    headers = {"accept": "application/vnd.github+json"} if "api.github.com" in url.lower() else {}
    client = buildClient(headers=headers, timeout=15, shouldVerifySsl=True)
    try:
        resp = await client.get(url)
        try:
            resp.raise_for_status()
            data = await resp.json()
        finally:
            resp.close()
    finally:
        client.close()
    if not isinstance(data, dict):
        raise ValueError("更新元数据格式无效")
    return data


class MultiWanUpdateService:
    """Checks, verifies, and stages multi_wan_pack updates aligned with GD3 UpdateService."""

    changed = Signal(object)

    def __init__(
        self,
        pack: MultiWanPack | None = None,
        *,
        config: MultiWanConfig | None = None,
        appDataDir: Path | None = None,
        featuresDir: Path | None = None,
        packDir: Path | None = None,
        gdVersion: str | None = None,
    ) -> None:
        self._pack = pack
        self._config = config if config is not None else (pack.config if pack is not None else None)
        self._appDataDir = appDataDir
        self._featuresDir = featuresDir
        self._packDir = packDir
        self._gdVersion = gdVersion
        self._activeWorkId: str | None = None
        self._activeThread: threading.Thread | None = None
        self._cancelEvent = threading.Event()
        self._info = PackUpdateInfo(
            targetId=PACK_NAME,
            currentVersion=self.currentVersion,
            state=UpdateState.IDLE,
        )

    @property
    def info(self) -> PackUpdateInfo:
        return self._info

    @property
    def currentVersion(self) -> str:
        manifest = getattr(self._pack, "manifest", None) if self._pack is not None else None
        if manifest is not None and getattr(manifest, "version", ""):
            return str(manifest.version).strip()
        return readCurrentVersion(self._packDir)

    @property
    def stagingDir(self) -> Path:
        base = self._appDataDir if self._appDataDir is not None else APP_DATA_DIR
        return Path(base) / "update_staging"

    @property
    def pendingPackDir(self) -> Path:
        base = self._featuresDir if self._featuresDir is not None else FEATURES_DIR
        return Path(base) / f"{PACK_NAME}_pending"

    @property
    def hostGdVersion(self) -> str:
        return str(self._gdVersion or GD_VERSION)

    def _runner(self):
        if self._pack is None:
            return None
        services = getattr(self._pack, "_services", None) or getattr(self._pack, "services", None)
        return services.coroutineRunner if services is not None else None

    def _emit(self, info: PackUpdateInfo) -> None:
        self._info = info
        runner = self._runner()
        if runner is not None:
            runner.post(self.changed.emit, info)
        else:
            self.changed.emit(info)

    def _submit(self, coro) -> str | threading.Thread:
        runner = self._runner()
        if runner is not None:
            workId = runner.submit(coro)
            self._activeWorkId = workId
            return workId

        def threadMain() -> None:
            asyncio.run(coro)

        thread = threading.Thread(target=threadMain, name="multi_wan_updater", daemon=True)
        self._activeThread = thread
        thread.start()
        return thread

    def cancel(self) -> None:
        self._cancelEvent.set()
        runner = self._runner()
        if runner is not None and self._activeWorkId is not None:
            runner.cancel(self._activeWorkId)
            self._activeWorkId = None

    def check(self, sourceOverride: str | None = None) -> str | threading.Thread | None:
        if self._info.state in (UpdateState.CHECKING, UpdateState.DOWNLOADING):
            return None
        self._cancelEvent.clear()
        return self._submit(self.checkAsync(sourceOverride))

    def download(self) -> str | threading.Thread | None:
        if self._info.state not in (UpdateState.AVAILABLE, UpdateState.FAILED):
            return None
        self._cancelEvent.clear()
        return self._submit(self.downloadAsync())

    def _resolveSourceText(self, sourceOverride: str | None = None) -> str:
        if sourceOverride is not None:
            return sourceOverride.strip()
        if self._config is not None:
            item = getattr(self._config, "updateSource", None)
            if item is not None:
                return str(item.value or "").strip()
        return ""

    def _isPendingVersionReady(self, expectedVersion: str) -> bool:
        pending = self.pendingPackDir
        manifestPath = pending / "manifest.toml"
        if not manifestPath.is_file() or not (pending / "pack.py").is_file():
            return False
        stagedVer = readCurrentVersion(pending)
        return bool(stagedVer) and parseVersion(stagedVer) == parseVersion(expectedVersion)

    async def checkAsync(self, sourceOverride: str | None = None) -> PackUpdateInfo:
        curVer = self.currentVersion
        self._emit(
            PackUpdateInfo(
                targetId=PACK_NAME,
                currentVersion=curVer,
                latestVersion=self._info.latestVersion,
                state=UpdateState.CHECKING,
                releaseUrl=self._info.releaseUrl,
            )
        )

        rawSource = self._resolveSourceText(sourceOverride)
        kind, value = parseUpdateSource(rawSource)
        if kind == "invalid":
            info = PackUpdateInfo(
                targetId=PACK_NAME,
                currentVersion=curVer,
                state=UpdateState.FAILED,
                error="更新源格式无效，请留空或填写 owner/repo 或 HTTPS 地址",
            )
            self._emit(info)
            return info

        try:
            meta = await self._fetchRemoteMeta(kind, value)
        except Exception as exc:
            logger.debug("检查 multi_wan_pack 更新失败: {}", repr(exc))
            info = PackUpdateInfo(
                targetId=PACK_NAME,
                currentVersion=curVer,
                state=UpdateState.FAILED,
                error=str(exc) or "无法获取最新版本信息",
            )
            self._emit(info)
            return info

        if self._cancelEvent.is_set():
            return self._info

        if meta is None:
            info = PackUpdateInfo(
                targetId=PACK_NAME,
                currentVersion=curVer,
                latestVersion=curVer,
                state=UpdateState.IDLE,
                error="",
            )
            self._emit(info)
            return info

        latestVer = meta["version"]
        gdMin = meta.get("gdMinVersion", "")
        if gdMin and isNewer(self.hostGdVersion, gdMin):
            logger.info("跳过 multi_wan_pack {} 更新: 需要 GD >= {}", latestVer, gdMin)
            info = PackUpdateInfo(
                targetId=PACK_NAME,
                currentVersion=curVer,
                latestVersion=latestVer,
                state=UpdateState.IDLE,
                releaseUrl=meta["releaseUrl"],
                changelog=meta["changelog"],
            )
            self._emit(info)
            return info

        if not latestVer or not isNewer(curVer, latestVer):
            info = PackUpdateInfo(
                targetId=PACK_NAME,
                currentVersion=curVer,
                latestVersion=latestVer or curVer,
                state=UpdateState.IDLE,
                releaseUrl=meta["releaseUrl"],
                changelog=meta["changelog"],
            )
            self._emit(info)
            return info

        state = UpdateState.READY if self._isPendingVersionReady(latestVer) else UpdateState.AVAILABLE
        info = PackUpdateInfo(
            targetId=PACK_NAME,
            currentVersion=curVer,
            latestVersion=latestVer,
            state=state,
            progress=100.0 if state == UpdateState.READY else 0.0,
            changelog=meta["changelog"],
            releaseUrl=meta["releaseUrl"],
            downloadUrl=meta["downloadUrl"],
            sha256=meta["sha256"],
            size=meta["size"],
            sourceKind=meta["sourceKind"],
            repoName=meta["repoName"],
            rawPath=meta["rawPath"],
            releaseTag=meta["releaseTag"],
            assetName=meta["assetName"],
        )
        self._emit(info)
        return info

    async def _fetchRemoteMeta(self, kind: str, value: str) -> dict[str, Any] | None:
        if kind == "default":
            kind = "repo"
            value = DEFAULT_UPDATE_REPO

        if kind == "repo":
            repo = Repo(value)
            try:
                data, _source = await fetchJson(repo, "main", "versions.json")
                parsed = parsePackMetaFromVersions(
                    data,
                    repoName=value,
                    defaultReleaseUrl=f"https://github.com/{value}/releases",
                )
                if parsed is not None:
                    return parsed
            except Exception as exc:
                logger.debug("从 {} 读取 versions.json 失败，回退 Releases API: {}", value, repr(exc))

            release = await fetchLatestRelease(repo)
            asset = matchPackAsset(release.assets)
            if asset is None:
                raise ValueError(f"仓库 {value} 最新版本中未找到 {DEFAULT_ARCHIVE_NAME}")
            ver = release.version.lstrip("vV")
            return {
                "version": ver,
                "sha256": "",
                "size": int(asset.size or 0),
                "gdMinVersion": "",
                "changelog": release.body,
                "releaseUrl": release.pageUrl or f"https://github.com/{value}/releases",
                "downloadUrl": asset.downloadUrl,
                "sourceKind": "release",
                "repoName": value,
                "rawPath": "",
                "releaseTag": release.version,
                "assetName": asset.name,
            }

        if kind == "release_api":
            data = await fetchJsonUrl(value)
            tag = str(data.get("tag_name") or data.get("name") or "").strip()
            ver = tag.lstrip("vV")
            assets = data.get("assets") or []
            asset = matchPackAsset(assets)
            if not ver or not isinstance(asset, dict) or not asset.get("browser_download_url"):
                raise ValueError(f"发布接口未返回有效的 {DEFAULT_ARCHIVE_NAME} 资产")
            return {
                "version": ver,
                "sha256": normalizeSha256(str(asset.get("digest") or "")),
                "size": int(asset.get("size") or 0),
                "gdMinVersion": "",
                "changelog": str(data.get("body") or "").strip(),
                "releaseUrl": str(data.get("html_url") or "").strip(),
                "downloadUrl": str(asset["browser_download_url"]).strip(),
                "sourceKind": "url",
                "repoName": "",
                "rawPath": "",
                "releaseTag": tag,
                "assetName": str(asset.get("name") or DEFAULT_ARCHIVE_NAME),
            }

        data = await fetchJsonUrl(value)
        return parsePackMetaFromVersions(data)

    async def downloadAsync(self) -> PackUpdateInfo:
        info = self._info
        if info.state not in (UpdateState.AVAILABLE, UpdateState.FAILED):
            return info

        self._emit(replace(info, state=UpdateState.DOWNLOADING, progress=0.0, error=""))

        staging = self.stagingDir
        staging.mkdir(parents=True, exist_ok=True)
        partPath = staging / f"{PACK_NAME}.zip.part"
        zipPath = staging / f"{PACK_NAME}.zip"
        lastEmitTime = 0.0
        lastPct = -1.0

        def onProgress(pct: float) -> None:
            nonlocal lastEmitTime, lastPct
            now = time.monotonic()
            clamped = max(0.0, min(99.0, float(pct)))
            if clamped - lastPct >= 1.0 or (now - lastEmitTime) >= 0.15:
                lastEmitTime = now
                lastPct = clamped
                self._emit(replace(self._info, state=UpdateState.DOWNLOADING, progress=clamped, error=""))

        try:
            await self._downloadArchive(info, partPath, onProgress)
            if self._cancelEvent.is_set():
                partPath.unlink(missing_ok=True)
                return self._info

            expectedSha = normalizeSha256(info.sha256)
            if expectedSha:
                actualSha = await toChecksum(partPath, "sha256", lambda _: None)
                if actualSha != parseChecksum(expectedSha):
                    partPath.unlink(missing_ok=True)
                    raise ValueError("更新包 SHA-256 校验失败，已删除文件")

            partPath.replace(zipPath)
            await asyncio.to_thread(safeExtractPackZip, zipPath, self.pendingPackDir)
            zipPath.unlink(missing_ok=True)

            readyInfo = replace(self._info, state=UpdateState.READY, progress=100.0, error="")
            self._emit(readyInfo)
            logger.info("multi_wan_pack 更新已暂存至 {}", self.pendingPackDir)
            return readyInfo
        except asyncio.CancelledError:
            partPath.unlink(missing_ok=True)
            raise
        except Exception as exc:
            partPath.unlink(missing_ok=True)
            logger.opt(exception=exc).warning("multi_wan_pack 更新下载或暂存失败")
            failedInfo = replace(
                self._info,
                state=UpdateState.FAILED,
                error=str(exc) or "下载或暂存更新失败",
            )
            self._emit(failedInfo)
            return failedInfo

    async def _downloadArchive(
        self,
        info: PackUpdateInfo,
        destPath: Path,
        onProgress,
    ) -> None:
        if info.sourceKind == "raw":
            repo = APP_REPO if info.repoName == APP_REPO.name else Repo(info.repoName)
            rawPath = info.rawPath or DEFAULT_RAW_PATH
            await fetchRawFile(repo, "main", rawPath, destPath, onProgress=onProgress)
            return
        if info.sourceKind == "release" and info.repoName and info.releaseTag and info.assetName:
            repo = APP_REPO if info.repoName == APP_REPO.name else Repo(info.repoName)
            await fetchReleaseAsset(repo, info.releaseTag, info.assetName, destPath, onProgress=onProgress)
            return
        if info.downloadUrl:
            await fetchFile(info.downloadUrl, destPath, onProgress=onProgress)
            return
        raise ValueError("缺少可用的更新包下载地址")
