#!/usr/bin/env bash
set -euo pipefail

PACK_ID="multi_wan_pack"
REPO="SaKuraSamui/Ghost-Downloader-MultiWAN"
FEATURES_DIR=""
ZIP_PATH=""
TARGET_VERSION=""
UNINSTALL=0

while [ "$#" -gt 0 ]; do
  case "$1" in
    --features-dir)
      FEATURES_DIR="${2:-}"
      shift 2
      ;;
    --zip)
      ZIP_PATH="${2:-}"
      shift 2
      ;;
    --version)
      TARGET_VERSION="${2:-}"
      shift 2
      ;;
    --uninstall)
      UNINSTALL=1
      shift
      ;;
    -h|--help)
      echo "Usage: install_multi_wan_pack.sh [--features-dir DIR] [--zip FILE] [--version VER] [--uninstall]"
      exit 0
      ;;
    *)
      echo "[ERROR] Unknown option: $1" >&2
      exit 1
      ;;
  esac
done

if [ -z "$FEATURES_DIR" ]; then
  OS_NAME="$(uname -s)"
  case "$OS_NAME" in
    Darwin)
      FEATURES_DIR="$HOME/Library/Application Support/GhostDownloader/features"
      ;;
    *)
      DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
      FEATURES_DIR="$DATA_HOME/GhostDownloader/features"
      ;;
  esac
fi

TARGET_DIR="$FEATURES_DIR/$PACK_ID"

is_gd_running() {
  if command -v pgrep >/dev/null 2>&1; then
    pgrep -fi "Ghost[-_ ]?Downloader" >/dev/null 2>&1 && return 0
  fi
  return 1
}

fetch_text() {
  local url="$1"
  if command -v curl >/dev/null 2>&1; then
    curl -fsSL -H "Accept: application/vnd.github+json" -H "User-Agent: Ghost-Downloader-MultiWAN-Installer" "$url"
  elif command -v wget >/dev/null 2>&1; then
    wget -qO- --header="Accept: application/vnd.github+json" --header="User-Agent: Ghost-Downloader-MultiWAN-Installer" "$url"
  else
    echo "[ERROR] 未找到 curl 或 wget，请手动下载后使用 --zip 指定路径。" >&2
    exit 1
  fi
}

download_file() {
  local url="$1"
  local dest="$2"
  if command -v curl >/dev/null 2>&1; then
    curl -fsSL "$url" -o "$dest"
  elif command -v wget >/dev/null 2>&1; then
    wget -qO "$dest" "$url"
  else
    echo "[ERROR] 未找到 curl 或 wget，请手动下载后使用 --zip 指定路径。" >&2
    exit 1
  fi
}

resolve_download_url() {
  local api_url
  if [ -n "$TARGET_VERSION" ]; then
    local clean_ver="${TARGET_VERSION#v}"
    clean_ver="${clean_ver#V}"
    api_url="https://api.github.com/repos/$REPO/releases/tags/v$clean_ver"
  else
    api_url="https://api.github.com/repos/$REPO/releases/latest"
  fi

  local payload
  payload="$(fetch_text "$api_url")"

  local url=""
  if command -v python3 >/dev/null 2>&1; then
    url="$(printf '%s' "$payload" | python3 -c '
import json, re, sys
data = json.load(sys.stdin)
for asset in data.get("assets") or []:
    name = str(asset.get("name") or "")
    if re.match(r"^multi_wan_pack.*\.zip$", name, re.IGNORECASE):
        print(asset.get("browser_download_url") or "")
        break
')"
  else
    url="$(printf '%s' "$payload" | grep -Eo '"browser_download_url"[[:space:]]*:[[:space:]]*"[^"]*multi_wan_pack[^"]*\.zip"' | head -n 1 | sed -E 's/.*"([^"]+)"$/\1/')"
  fi

  if [ -z "$url" ]; then
    echo "[ERROR] 在 $REPO 发布版本中未找到 multi_wan_pack-*.zip 资产。" >&2
    exit 1
  fi
  printf '%s' "$url"
}

if [ "$UNINSTALL" -eq 1 ]; then
  if [ -e "$TARGET_DIR" ]; then
    rm -rf "$TARGET_DIR"
    echo "[OK] 已卸载 $PACK_ID ($TARGET_DIR)"
  else
    echo "[INFO] 未检测到已安装的 $PACK_ID ($TARGET_DIR)"
  fi
  if is_gd_running; then
    echo "[提示] 检测到 Ghost Downloader 3 正在运行，请重启 Ghost Downloader 3 生效。"
  else
    echo "[完成] 卸载完成。"
  fi
  exit 0
fi

TEMP_ROOT="$(mktemp -d)"
STAGE_DIR=""
cleanup() {
  rm -rf "$TEMP_ROOT"
  if [ -n "$STAGE_DIR" ] && [ -e "$STAGE_DIR" ]; then
    rm -rf "$STAGE_DIR"
  fi
}
trap cleanup EXIT

EXTRACT_DIR="$TEMP_ROOT/extract"
ZIP_FILE="$TEMP_ROOT/multi_wan_pack.zip"
mkdir -p "$EXTRACT_DIR"

if [ -n "$ZIP_PATH" ]; then
  if [ ! -f "$ZIP_PATH" ]; then
    echo "[ERROR] 指定的压缩包不存在: $ZIP_PATH" >&2
    exit 1
  fi
  ZIP_FILE="$ZIP_PATH"
  echo "[1/3] 使用本地压缩包: $ZIP_FILE"
else
  echo "[1/3] 正在从 $REPO 获取最新发布包 ..."
  DOWNLOAD_URL="$(resolve_download_url)"
  ZIP_FILE="$TEMP_ROOT/$(basename "$DOWNLOAD_URL")"
  echo "[1/3] 正在下载 $(basename "$ZIP_FILE") ..."
  download_file "$DOWNLOAD_URL" "$ZIP_FILE"
fi

echo "[2/3] 正在解压并校验功能包 ..."
if command -v unzip >/dev/null 2>&1; then
  unzip -q "$ZIP_FILE" -d "$EXTRACT_DIR"
elif command -v python3 >/dev/null 2>&1; then
  python3 -m zipfile -e "$ZIP_FILE" "$EXTRACT_DIR"
else
  echo "[ERROR] 未找到 unzip 或 python3，无法解压功能包。" >&2
  exit 1
fi

SOURCE_DIR="$EXTRACT_DIR"
if [ ! -f "$SOURCE_DIR/manifest.toml" ]; then
  if [ -f "$EXTRACT_DIR/$PACK_ID/manifest.toml" ]; then
    SOURCE_DIR="$EXTRACT_DIR/$PACK_ID"
  else
    echo "[ERROR] 功能包校验失败: 未找到 manifest.toml" >&2
    exit 1
  fi
fi
if [ ! -f "$SOURCE_DIR/pack.py" ]; then
  echo "[ERROR] 功能包校验失败: 未找到 pack.py" >&2
  exit 1
fi

echo "[3/3] 正在安装到 $TARGET_DIR ..."
mkdir -p "$FEATURES_DIR"
STAGE_DIR="$FEATURES_DIR/${PACK_ID}_staging_$$"
cp -R "$SOURCE_DIR" "$STAGE_DIR"
rm -rf "$TARGET_DIR"
mv "$STAGE_DIR" "$TARGET_DIR"
STAGE_DIR=""

echo "[OK] $PACK_ID 安装成功: $TARGET_DIR"
if is_gd_running; then
  echo "[提示] 检测到 Ghost Downloader 3 正在运行，请重启 Ghost Downloader 3 生效。"
else
  echo "[提示] 启动 Ghost Downloader 3 后即可在 设置 -> 多网卡与多拨叠加 中配置。"
fi
