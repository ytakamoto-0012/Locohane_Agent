# 公式の Python（NuGet 版。インストール不要で、フォルダに置くだけで動く）を取得して -Dest へ置く。
# setup.bat と make_offline_kit.bat が、Python が無いときだけ呼ぶ。中身が正しいこと（SHA-256 と署名）を確かめる。
param([Parameter(Mandatory = $true)][string]$Dest, [switch]$Yes)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$Version = '3.12.10'
$Sha256 = '0eb85c2dfccccf1b17352de4c397f69194035b7d37149eacc16f1147d93de3b8'
$Url = "https://api.nuget.org/v3-flatcontainer/python/$Version/python.$Version.nupkg"
$Ja = (Get-UICulture).TwoLetterISOLanguageName -eq 'ja'
function T($ja, $en) { if ($Ja) { $ja } else { $en } }

Write-Host ''
Write-Host (T 'Locohane を動かすための Python が、このフォルダにありません。次のものをダウンロードします。' 'The Python that runs Locohane is not in this folder. The following will be downloaded.')
Write-Host ''
Write-Host (T "  名前      : Python $Version（64bit）" "  Name     : Python $Version (64-bit)")
Write-Host (T '  何か      : プログラミング言語 Python の本体。Locohane はこの上で動きます' '  What     : the Python runtime. Locohane runs on it')
Write-Host (T '  作った人  : Python Software Foundation（公式）' '  Made by  : Python Software Foundation (official)')
Write-Host (T "  入手元    : $Url" "  From     : $Url")
Write-Host (T '  大きさ    : 約 15MB' '  Size     : about 15 MB')
Write-Host (T '  ライセンス: PSF License（無料・商用可）' '  License  : PSF License (free, commercial use allowed)')
Write-Host (T "  置き場所  : $Dest" "  Saved to : $Dest")
Write-Host (T '  Windows へのインストールや、設定の変更はしません。' '  Nothing is installed into Windows and no Windows setting is changed.')
Write-Host ''
if (-not $Yes) {
    $answer = Read-Host (T 'ダウンロードしますか？ [y/N]' 'Download it? [y/N]')
    if ($answer -notmatch '^\s*[yY]') { Write-Host (T '中止しました。' 'Canceled.'); exit 1 }
}
$work = "$Dest.part"
try {
    if (Test-Path -LiteralPath $work) { Remove-Item -LiteralPath $work -Recurse -Force }
    [IO.Directory]::CreateDirectory($work) | Out-Null
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    Invoke-WebRequest -UseBasicParsing -Uri $Url -OutFile "$work\python.zip"
    if ((Get-FileHash -LiteralPath "$work\python.zip" -Algorithm SHA256).Hash -ne $Sha256) {
        throw (T 'ダウンロードしたファイルが壊れているか、中身が変わっています（SHA-256 が一致しません）。' 'The downloaded file is broken or was changed (SHA-256 does not match).')
    }
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [IO.Compression.ZipFile]::ExtractToDirectory("$work\python.zip", "$work\x")
    $sign = Get-AuthenticodeSignature -LiteralPath "$work\x\tools\python.exe"
    if ($sign.Status -ne 'Valid' -or $sign.SignerCertificate.Subject -notmatch 'O=Python Software Foundation') {
        throw (T "python.exe の署名を確かめられません（$($sign.Status)）。" "The signature of python.exe could not be verified ($($sign.Status)).")
    }
    if (Test-Path -LiteralPath $Dest) { Remove-Item -LiteralPath $Dest -Recurse -Force }
    Move-Item -LiteralPath "$work\x\tools" -Destination $Dest
    Write-Host (T 'Python を置きました（SHA-256 と署名を確認済み）。' 'Python is ready (SHA-256 and signature verified).')
} catch {
    Write-Host (T "Python を取得できませんでした: $_" "Could not get Python: $_") -ForegroundColor Red
    Write-Host (T 'インターネットにつながらない PC では、つながる PC で make_offline_kit.bat を実行して作った一式を使ってください。' 'On a PC without the Internet, use the kit made by make_offline_kit.bat on a connected PC.')
    exit 1
} finally {
    if (Test-Path -LiteralPath $work) { Remove-Item -LiteralPath $work -Recurse -Force }
}
exit 0
