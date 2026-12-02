# ============================================================
#  Cai / cap nhat Tro ly hoa don tren Windows - tu dong het.
#  - Cai Python 3.12 neu may chua co (winget, hoac tai tu python.org)
#  - Tai ma nguon moi nhat tu GitHub (khong can Git)
#  - Cai thu vien, nap cau hinh, cho tu chay khi mo may, roi bat chuong trinh
#
#  Cach chay:
#    * File CaiDat-TroLyHoaDon.cmd (da chua san cau hinh): bam dup.
#    * Hoac mo PowerShell va dan:
#        irm https://raw.githubusercontent.com/doxuta/tro-ly-hoa-don/main/cai-dat.ps1 | iex
#    * Cap nhat: bam dup cap-nhat.bat trong thu muc chuong trinh.
# ============================================================

$ErrorActionPreference = 'Continue'
$ProgressPreference = 'SilentlyContinue'
try { [Console]::OutputEncoding = [Text.Encoding]::UTF8 } catch {}
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

$Repo = 'doxuta/tro-ly-hoa-don'
$ZipUrl = "https://github.com/$Repo/archive/refs/heads/main.zip"
$AppDir = Join-Path $env:USERPROFILE 'TroLyHoaDon'
$Mode = if ($env:TLHD_MODE) { $env:TLHD_MODE } else { 'install' }
$env:PYTHONUTF8 = '1'

function Say([string]$text) { Write-Host "==> $text" -ForegroundColor Cyan }

function Update-PathFromRegistry {
    $env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' + [Environment]::GetEnvironmentVariable('Path', 'User')
}

function Test-Python([object[]]$cmd) {
    try {
        $exe = $cmd[0]
        $rest = @()
        if ($cmd.Count -gt 1) { $rest = $cmd[1..($cmd.Count - 1)] }
        $out = & $exe @rest -c "import sys; print(sys.executable if sys.version_info >= (3, 11) else '')" 2>$null
        if ($LASTEXITCODE -eq 0 -and $out) {
            $path = ("$out").Trim()
            if ($path -and (Test-Path -LiteralPath $path)) { return $path }
        }
    } catch {}
    return $null
}

function Find-Python {
    $cands = New-Object System.Collections.ArrayList
    if (Get-Command py -ErrorAction SilentlyContinue) {
        [void]$cands.Add(@('py', '-3.12'))
        [void]$cands.Add(@('py', '-3'))
    }
    foreach ($v in '312', '313', '311', '314') {
        foreach ($p in @((Join-Path $env:LOCALAPPDATA "Programs\Python\Python$v\python.exe"),
                         (Join-Path $env:ProgramFiles "Python$v\python.exe"))) {
            if (Test-Path -LiteralPath $p) { [void]$cands.Add(@($p)) }
        }
    }
    # Bo qua 'python' gia cua Microsoft Store (WindowsApps): chay no se mo Store
    $pyCmd = Get-Command python -ErrorAction SilentlyContinue
    if ($pyCmd -and $pyCmd.Source -notlike '*WindowsApps*') { [void]$cands.Add(@($pyCmd.Source)) }
    foreach ($c in $cands) {
        $found = Test-Python $c
        if ($found) { return $found }
    }
    return $null
}

function Install-Python {
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        Say 'Cai Python 3.12 bang winget...'
        winget install --id Python.Python.3.12 -e --source winget --scope user --silent --accept-package-agreements --accept-source-agreements | Out-Host
        Update-PathFromRegistry
        $p = Find-Python
        if ($p) { return $p }
    }
    Say 'Tai bo cai Python 3.12 tu python.org...'
    $setup = Join-Path $env:TEMP 'python-3.12-setup.exe'
    Invoke-WebRequest -UseBasicParsing -Uri 'https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.exe' -OutFile $setup -ErrorAction Stop
    Start-Process -FilePath $setup -ArgumentList '/quiet', 'InstallAllUsers=0', 'PrependPath=1', 'Include_launcher=1', 'Include_test=0' -Wait -ErrorAction Stop
    Remove-Item -LiteralPath $setup -Force -ErrorAction SilentlyContinue
    Update-PathFromRegistry
    return Find-Python
}

function Stop-App {
    $procs = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
        ($_.Name -eq 'cmd.exe' -and $_.CommandLine -match 'chay\.bat') -or
        ($_.Name -eq 'python.exe' -and $_.CommandLine -match 'trolyhoadon\s+run')
    }
    if ($procs) {
        Say 'Tat ban dang chay...'
        foreach ($p in $procs) { try { Stop-Process -Id $p.ProcessId -Force -ErrorAction Stop } catch {} }
        Start-Sleep -Seconds 2
    }
}

function Get-Code {
    if ((Test-Path -LiteralPath (Join-Path $AppDir '.git')) -and (Get-Command git -ErrorAction SilentlyContinue)) {
        Say 'Cap nhat ma nguon (git pull)...'
        git -C $AppDir pull --ff-only
        if ($LASTEXITCODE -ne 0) { throw 'git pull khong thanh cong.' }
        return
    }
    Say 'Tai ma nguon moi nhat tu GitHub...'
    $zip = Join-Path $env:TEMP 'tro-ly-hoa-don.zip'
    $tmp = Join-Path $env:TEMP ('tlhd-' + [guid]::NewGuid().ToString('N'))
    Invoke-WebRequest -UseBasicParsing -Uri $ZipUrl -OutFile $zip -ErrorAction Stop
    Expand-Archive -LiteralPath $zip -DestinationPath $tmp -Force -ErrorAction Stop
    $src = Get-ChildItem -LiteralPath $tmp -Directory | Select-Object -First 1
    if (-not $src) { throw 'File tai ve khong dung.' }
    New-Item -ItemType Directory -Force -Path $AppDir -ErrorAction Stop | Out-Null
    robocopy $src.FullName $AppDir /E /R:2 /W:2 /NFL /NDL /NJH /NJS /NP /XD .venv du-lieu .git /XF config.toml | Out-Null
    $rc = $LASTEXITCODE
    Remove-Item -LiteralPath $zip -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
    if ($rc -ge 8) { throw "Chep file khong thanh cong (robocopy ma $rc)." }
    # File .bat phai xuong dong kieu Windows (CRLF)
    Get-ChildItem -LiteralPath $AppDir -Filter *.bat | ForEach-Object {
        $t = [IO.File]::ReadAllText($_.FullName)
        $t = ($t -replace "`r`n", "`n") -replace "`n", "`r`n"
        [IO.File]::WriteAllText($_.FullName, $t)
    }
}

function Install-Dependencies([string]$py) {
    $venvPy = Join-Path $AppDir '.venv\Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $venvPy)) {
        Say 'Tao moi truong Python rieng (.venv)...'
        & $py -m venv (Join-Path $AppDir '.venv') | Out-Host
        if (-not (Test-Path -LiteralPath $venvPy)) { throw 'Khong tao duoc moi truong Python (.venv).' }
    }
    Say 'Cai thu vien (lan dau mat vai phut)...'
    & $venvPy -m pip install --disable-pip-version-check -q --upgrade pip | Out-Host
    & $venvPy -m pip install --disable-pip-version-check -q -r (Join-Path $AppDir 'requirements.txt') | Out-Host
    if ($LASTEXITCODE -ne 0) { throw 'Khong cai duoc thu vien. Kiem tra mang Internet roi chay lai.' }
    return $venvPy
}

function Set-Configuration([string]$venvPy) {
    Set-Location -LiteralPath $AppDir -ErrorAction Stop
    if (-not (Test-Path -LiteralPath 'config.toml')) { Copy-Item 'config.example.toml' 'config.toml' -ErrorAction Stop }
    $json = $null
    if ($TlhdConfigJson) { $json = $TlhdConfigJson }  # do file CaiDat-*.cmd dat san
    if (-not $json -and $Mode -eq 'install') {
        $has = & $venvPy -c "from trolyhoadon.config import get_secret; print('1' if get_secret('telegram_token') else '')"
        if (-not ("$has").Trim()) {
            $token = Read-Host 'Dan token bot Telegram (Enter de bo qua)'
            if ($token) { $json = (@{ secrets = @{ telegram_token = $token.Trim() } } | ConvertTo-Json -Compress) }
        }
    }
    if ($json) {
        Say 'Nap cau hinh (MST, bot Telegram, mat khau vao Windows Credential Manager)...'
        $tmpCfg = Join-Path $env:TEMP ('tlhd-' + [guid]::NewGuid().ToString('N') + '.json')
        [IO.File]::WriteAllText($tmpCfg, $json)
        & $venvPy -m trolyhoadon apply-setup $tmpCfg --delete
        if ($LASTEXITCODE -ne 0) { throw 'Khong nap duoc cau hinh.' }
    }
}

function Set-Autostart {
    $shell = New-Object -ComObject WScript.Shell -ErrorAction Stop
    $lnk = $shell.CreateShortcut((Join-Path ([Environment]::GetFolderPath('Startup')) 'Tro ly hoa don.lnk'))
    $lnk.TargetPath = Join-Path $AppDir 'chay.bat'
    $lnk.WorkingDirectory = $AppDir
    $lnk.WindowStyle = 7
    $lnk.Save()
}

try {
    Write-Host ''
    Write-Host '========== TRO LY HOA DON ==========' -ForegroundColor Green
    Write-Host "Thu muc cai: $AppDir"
    Stop-App
    $py = Find-Python
    if (-not $py) { $py = Install-Python }
    if (-not $py) { throw 'Khong cai duoc Python. Cai tay Python 3.12 tu python.org roi chay lai.' }
    Say "Dung Python: $py"
    Get-Code
    $venvPy = Install-Dependencies $py
    Set-Configuration $venvPy
    Say 'Cho chuong trinh tu chay khi mo may...'
    Set-Autostart
    Say 'Kiem tra...'
    & $venvPy -m trolyhoadon doctor
    Say 'Bat Tro ly hoa don (cua so thu nho duoi thanh tac vu)...'
    Start-Process -FilePath (Join-Path $AppDir 'chay.bat') -WorkingDirectory $AppDir -WindowStyle Minimized
    Write-Host ''
    Write-Host 'XONG. Bot Telegram se nhan ve dien thoai khi da chay.' -ForegroundColor Green
    Write-Host 'Thu muc "Hoa don" tren Desktop: keo PDF vao "1. Tha hoa don vao day".'
} catch {
    Write-Host ''
    Write-Host "LOI: $($_.Exception.Message)" -ForegroundColor Red
    Write-Host 'Chup man hinh nay gui cho nguoi cai dat.' -ForegroundColor Yellow
}
