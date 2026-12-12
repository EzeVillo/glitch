param(
    [string]$SdkRoot = "$env:LOCALAPPDATA\Android\Sdk",
    [string]$BuildToolsVersion = "36.1.0",
    [string]$JdkBin = "$env:USERPROFILE\.jdks\ms-21.0.9\bin"
)

$ErrorActionPreference = "Stop"
$sourceRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$projectRoot = Split-Path -Parent $sourceRoot
$buildRoot = Join-Path $sourceRoot "build"
$toolsRoot = Join-Path $SdkRoot "build-tools\$BuildToolsVersion"
$androidJar = Join-Path $SdkRoot "platforms\android-36\android.jar"
$aapt2 = Join-Path $toolsRoot "aapt2.exe"
$aapt = Join-Path $toolsRoot "aapt.exe"
$d8 = Join-Path $toolsRoot "d8.bat"
$zipalign = Join-Path $toolsRoot "zipalign.exe"
$apksigner = Join-Path $toolsRoot "apksigner.bat"
$javac = Join-Path $JdkBin "javac.exe"
$jar = Join-Path $JdkBin "jar.exe"
$keystore = Join-Path $env:USERPROFILE ".android\debug.keystore"
$assetSource = Join-Path $sourceRoot "assets"

foreach ($path in @($androidJar, $aapt2, $aapt, $d8, $zipalign, $apksigner, $javac, $jar, $keystore, $assetSource)) {
    if (-not (Test-Path -LiteralPath $path)) {
        throw "Falta una dependencia de compilacion: $path"
    }
}

if (Test-Path -LiteralPath $buildRoot) {
    Remove-Item -LiteralPath $buildRoot -Recurse -Force
}
$classesRoot = Join-Path $buildRoot "classes"
$dexRoot = Join-Path $buildRoot "dex"
$assetRoot = Join-Path $buildRoot "assets"
New-Item -ItemType Directory -Force -Path $classesRoot, $dexRoot, $assetRoot | Out-Null
Copy-Item -Path (Join-Path $assetSource "*") -Destination $assetRoot

$resourcesApk = Join-Path $buildRoot "resources.apk"
& $aapt2 link -I $androidJar --manifest (Join-Path $sourceRoot "AndroidManifest.xml") `
    --min-sdk-version 21 --target-sdk-version 21 `
    --version-code 5 --version-name 4.1 -o $resourcesApk
if ($LASTEXITCODE -ne 0) { throw "aapt2 link fallo" }

$javaFiles = @(Get-ChildItem -LiteralPath (Join-Path $sourceRoot "src") -Recurse -Filter "*.java" | ForEach-Object { $_.FullName })
& $javac -encoding UTF-8 -source 8 -target 8 -bootclasspath $androidJar -d $classesRoot $javaFiles
if ($LASTEXITCODE -ne 0) { throw "javac fallo" }

$classesJar = Join-Path $buildRoot "classes.jar"
Push-Location $classesRoot
try {
    & $jar cf $classesJar .
    if ($LASTEXITCODE -ne 0) { throw "jar fallo" }
} finally {
    Pop-Location
}

& $d8 --lib $androidJar --min-api 21 --output $dexRoot $classesJar
if ($LASTEXITCODE -ne 0) { throw "d8 fallo" }

if (-not (Test-Path -LiteralPath (Join-Path $dexRoot "classes.dex"))) {
    throw "d8 no genero classes.dex"
}
Copy-Item -LiteralPath (Join-Path $dexRoot "classes.dex") -Destination (Join-Path $buildRoot "classes.dex") -Force
$unsignedApk = Join-Path $buildRoot "glitch-unsigned.apk"
Copy-Item -LiteralPath $resourcesApk -Destination $unsignedApk
Push-Location $buildRoot
try {
    & $aapt add '-0' 'dex' $unsignedApk "classes.dex"
    if ($LASTEXITCODE -ne 0) { throw "No se pudo agregar classes.dex" }
    Get-ChildItem -LiteralPath $assetRoot -File | ForEach-Object {
        & $aapt add $unsignedApk ("assets/" + $_.Name)
        if ($LASTEXITCODE -ne 0) { throw "No se pudo agregar $($_.Name)" }
    }
} finally {
    Pop-Location
}

# aapt add always compresses. Android maps classes.dex only when it is stored.
& "C:\Python314\python.exe" -c @"
import zipfile, os
src_path = r'$unsignedApk'
dst_path = src_path + '.tmp'
with zipfile.ZipFile(src_path, 'r') as src, zipfile.ZipFile(dst_path, 'w') as dst:
    for info in src.infolist():
        data = src.read(info.filename)
        out = zipfile.ZipInfo(filename=info.filename, date_time=info.date_time)
        stored = info.filename == 'classes.dex' or info.filename.endswith('.wav')
        out.compress_type = zipfile.ZIP_STORED if stored else info.compress_type
        out.external_attr = info.external_attr
        dst.writestr(out, data)
os.replace(dst_path, src_path)
"@
if ($LASTEXITCODE -ne 0) { throw "No se pudo dejar classes.dex sin comprimir" }

$alignedApk = Join-Path $buildRoot "glitch-aligned.apk"
& $zipalign -f -p 4 $unsignedApk $alignedApk
if ($LASTEXITCODE -ne 0) { throw "zipalign fallo" }

$outputApk = Join-Path $buildRoot "glitch-kiosk.apk"
& $apksigner sign --ks $keystore --ks-key-alias androiddebugkey --ks-pass pass:android --key-pass pass:android --out $outputApk $alignedApk
if ($LASTEXITCODE -ne 0) { throw "apksigner fallo" }
& $apksigner verify --min-sdk-version 21 $outputApk
if ($LASTEXITCODE -ne 0) { throw "La verificacion de firma fallo" }
Write-Host "APK: $outputApk"
