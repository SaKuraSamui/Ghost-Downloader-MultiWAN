param(
    [string]$FeaturesDir = "",
    [string]$ZipPath = "",
    [string]$Version = "",
    [switch]$Uninstall
)

$ErrorActionPreference = "Stop"

$PackId = "multi_wan_pack"
$Repo = "SaKuraSamui/Ghost-Downloader-MultiWAN"

if ([string]::IsNullOrWhiteSpace($FeaturesDir)) {
    if ([string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
        throw "无法确定 LOCALAPPDATA 目录，请使用 -FeaturesDir 手动指定 features 路径。"
    }
    $FeaturesDir = Join-Path $env:LOCALAPPDATA "GhostDownloader\features"
}

$TargetDir = Join-Path $FeaturesDir $PackId

function Test-GdRunning {
    $procs = Get-Process -ErrorAction SilentlyContinue | Where-Object {
        $_.ProcessName -match "Ghost[-_ ]?Downloader"
    }
    return ($null -ne $procs -and @($procs).Count -gt 0)
}

function Resolve-ReleaseDownloadUrl {
    param(
        [string]$RepoName,
        [string]$TargetVersion
    )

    $headers = @{
        "Accept" = "application/vnd.github+json"
        "User-Agent" = "Ghost-Downloader-MultiWAN-Installer"
    }

    if (-not [string]::IsNullOrWhiteSpace($TargetVersion)) {
        $cleanVer = $TargetVersion.Trim().TrimStart("v", "V")
        $tag = "v$cleanVer"
        $apiUrl = "https://api.github.com/repos/$RepoName/releases/tags/$tag"
    } else {
        $apiUrl = "https://api.github.com/repos/$RepoName/releases/latest"
    }

    $release = Invoke-RestMethod -Uri $apiUrl -Headers $headers
    $asset = $release.assets | Where-Object { $_.name -match "^multi_wan_pack.*\.zip$" } | Select-Object -First 1
    if ($null -eq $asset -or [string]::IsNullOrWhiteSpace($asset.browser_download_url)) {
        throw "在 $RepoName 发布版本中未找到 multi_wan_pack-*.zip 资产。"
    }
    return [PSCustomObject]@{
        Name = [string]$asset.name
        Url  = [string]$asset.browser_download_url
    }
}

if ($Uninstall) {
    if (Test-Path -LiteralPath $TargetDir) {
        Remove-Item -LiteralPath $TargetDir -Recurse -Force
        Write-Host "[OK] 已卸载 $PackId ($TargetDir)" -ForegroundColor Green
    } else {
        Write-Host "[INFO] 未检测到已安装的 $PackId ($TargetDir)" -ForegroundColor Yellow
    }
    if (Test-GdRunning) {
        Write-Host "[提示] 检测到 Ghost Downloader 3 正在运行，请重启 Ghost Downloader 3 生效。" -ForegroundColor Cyan
    } else {
        Write-Host "[完成] 卸载完成。" -ForegroundColor Green
    }
    return
}

$TempRoot = Join-Path ([IO.Path]::GetTempPath()) ("multi_wan_pack_" + [Guid]::NewGuid().ToString("N"))
$ExtractDir = Join-Path $TempRoot "extract"
$ZipFile = Join-Path $TempRoot "multi_wan_pack.zip"
$StageDir = ""

try {
    New-Item -ItemType Directory -Path $ExtractDir -Force | Out-Null

    if (-not [string]::IsNullOrWhiteSpace($ZipPath)) {
        if (-not (Test-Path -LiteralPath $ZipPath)) {
            throw "指定的压缩包不存在: $ZipPath"
        }
        $ZipFile = (Resolve-Path -LiteralPath $ZipPath).Path
        Write-Host "[1/3] 使用本地压缩包: $ZipFile"
    } else {
        [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
        Write-Host "[1/3] 正在从 $Repo 获取最新发布包 ..."
        $resolved = Resolve-ReleaseDownloadUrl -RepoName $Repo -TargetVersion $Version
        $ZipFile = Join-Path $TempRoot $resolved.Name
        Write-Host "[1/3] 正在下载 $($resolved.Name) ..."
        Invoke-WebRequest -Uri $resolved.Url -OutFile $ZipFile -UseBasicParsing
    }

    Write-Host "[2/3] 正在解压并校验功能包 ..."
    Expand-Archive -LiteralPath $ZipFile -DestinationPath $ExtractDir -Force

    $SourceDir = $ExtractDir
    if (-not (Test-Path -LiteralPath (Join-Path $SourceDir "manifest.toml"))) {
        $NestedDir = Join-Path $ExtractDir $PackId
        if (Test-Path -LiteralPath (Join-Path $NestedDir "manifest.toml")) {
            $SourceDir = $NestedDir
        } else {
            throw "功能包校验失败: 未找到 manifest.toml"
        }
    }
    if (-not (Test-Path -LiteralPath (Join-Path $SourceDir "pack.py"))) {
        throw "功能包校验失败: 未找到 pack.py"
    }

    Write-Host "[3/3] 正在安装到 $TargetDir ..."
    New-Item -ItemType Directory -Path $FeaturesDir -Force | Out-Null

    $StageDir = Join-Path $FeaturesDir ($PackId + "_staging_" + [Guid]::NewGuid().ToString("N").Substring(0, 8))
    Copy-Item -LiteralPath $SourceDir -Destination $StageDir -Recurse -Force

    if (Test-Path -LiteralPath $TargetDir) {
        Remove-Item -LiteralPath $TargetDir -Recurse -Force
    }
    Move-Item -LiteralPath $StageDir -Destination $TargetDir
    $StageDir = ""

    Write-Host "[OK] $PackId 安装成功: $TargetDir" -ForegroundColor Green
    if (Test-GdRunning) {
        Write-Host "[提示] 检测到 Ghost Downloader 3 正在运行，请重启 Ghost Downloader 3 生效。" -ForegroundColor Cyan
    } else {
        Write-Host "[提示] 启动 Ghost Downloader 3 后即可在 设置 -> 多网卡与多拨叠加 中配置。" -ForegroundColor Cyan
    }
} finally {
    if (-not [string]::IsNullOrWhiteSpace($StageDir) -and (Test-Path -LiteralPath $StageDir)) {
        Remove-Item -LiteralPath $StageDir -Recurse -Force -ErrorAction SilentlyContinue
    }
    if (Test-Path -LiteralPath $TempRoot) {
        Remove-Item -LiteralPath $TempRoot -Recurse -Force -ErrorAction SilentlyContinue
    }
}
