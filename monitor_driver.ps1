# Installs or removes the Virtual Display Driver with a single 1280x800 monitor. Needs an elevated PowerShell.
#   .\monitor_driver.ps1 -Source <folder with MttVDD.inf> [-Log <file>]
#   .\monitor_driver.ps1 -Uninstall
param(
    [string]$Source,
    [switch]$Uninstall,
    [string]$Log
)

$ErrorActionPreference = "Stop"
$settingsRoot = "C:\VirtualDisplayDriver"
$hardwareId = "Root\MttVDD"
# Version 26.12.3, x64.
$expected = @{
    "MttVDD.cat" = "ee3501e3120210e16cf198b57cac55b23f4ad41a58f597199d99c47d6a5f5ac8"
    "MttVDD.dll" = "b0e39e6ea01171f1dca7b047d09100400f40883ce6a4fe1b37eb80ac095d7828"
    "MttVDD.inf" = "2cb2bbf71a3174bc37e5e12be245eb8b767b6b3aac0ab2b36da55ccc61f943b9"
}

function Write-Step([string]$text) {
    Write-Host $text
    if ($Log) { Add-Content -LiteralPath $Log -Value $text -Encoding UTF8 }
}

function Get-VirtualDisplay {
    Get-PnpDevice -Class Display -ErrorAction SilentlyContinue | Where-Object {
        (Get-PnpDeviceProperty -InstanceId $_.InstanceId -KeyName DEVPKEY_Device_HardwareIds).Data -contains $hardwareId
    }
}

function Get-DriverPackage {
    Get-CimInstance Win32_PnPSignedDriver -Filter "DeviceName='Virtual Display Driver'" |
        Select-Object -ExpandProperty InfName -Unique
}

try {
    $me = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
    if (-not $me.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { throw "Hace falta una PowerShell de administrador" }

    if ($Uninstall) {
        $packages = @(Get-DriverPackage)
        foreach ($device in @(Get-VirtualDisplay)) {
            pnputil /remove-device $device.InstanceId | Out-Null
            Write-Step "dispositivo quitado: $($device.InstanceId) (código $LASTEXITCODE)"
        }
        foreach ($package in $packages) {
            if ($package -notmatch '^oem\d+\.inf$') { continue }
            pnputil /delete-driver $package /uninstall | Out-Null
            Write-Step "driver quitado: $package (código $LASTEXITCODE)"
        }
        Write-Step "La configuración queda en $settingsRoot"
        Write-Step "FIN ok"
        return
    }

    if (@(Get-VirtualDisplay).Count -gt 0) { throw "El monitor virtual ya está instalado" }
    # A copy only administrators can change, checked after copying.
    $work = Join-Path $env:ProgramData ("glitch-vdd-" + [guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Path $work | Out-Null
    icacls $work /inheritance:r /grant "*S-1-5-32-544:(OI)(CI)F" "*S-1-5-18:(OI)(CI)F" | Out-Null
    try {
        foreach ($name in $expected.Keys) {
            Copy-Item -LiteralPath (Join-Path $Source $name) -Destination $work
            $hash = (Get-FileHash -LiteralPath (Join-Path $work $name) -Algorithm SHA256).Hash
            if ($hash -ne $expected[$name]) { throw "$name no es el archivo revisado" }
        }
        foreach ($name in "MttVDD.cat", "MttVDD.dll") {
            if ((Get-AuthenticodeSignature -LiteralPath (Join-Path $work $name)).Status -ne "Valid") { throw "Firma no válida: $name" }
        }
        Write-Step "archivos verificados"

        [xml]$settings = Get-Content -LiteralPath (Join-Path $Source "vdd_settings.xml") -Raw -Encoding UTF8
        $root = $settings.vdd_settings
        $rates = $root.SelectSingleNode("global")
        @($rates.SelectNodes("g_refresh_rate")) | Select-Object -Skip 1 | ForEach-Object { [void]$rates.RemoveChild($_) }
        $rates.SelectSingleNode("g_refresh_rate").InnerText = "60"
        $modes = $root.SelectSingleNode("resolutions")
        @($modes.SelectNodes("resolution")) | Select-Object -Skip 1 | ForEach-Object { [void]$modes.RemoveChild($_) }
        $modes.SelectSingleNode("resolution/width").InnerText = "1280"
        $modes.SelectSingleNode("resolution/height").InnerText = "800"
        $preferred = $root.SelectSingleNode("auto_resolutions/preferred_mode")
        $preferred.SelectSingleNode("fallback_width").InnerText = "1280"
        $preferred.SelectSingleNode("fallback_height").InnerText = "800"
        $root.SelectSingleNode("monitors/count").InnerText = "1"
        New-Item -ItemType Directory -Force -Path $settingsRoot | Out-Null
        $settings.Save((Join-Path $settingsRoot "vdd_settings.xml"))
        Write-Step "configuración guardada en $settingsRoot"

        Add-Type -TypeDefinition @"
using System;
using System.ComponentModel;
using System.Runtime.InteropServices;
using System.Text;
public static class RootDevice {
    [StructLayout(LayoutKind.Sequential)]
    struct DevInfo { public int Size; public Guid Class; public int Inst; public IntPtr Reserved; }
    [DllImport("setupapi.dll", SetLastError = true)]
    static extern IntPtr SetupDiCreateDeviceInfoList(ref Guid cls, IntPtr parent);
    [DllImport("setupapi.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    static extern bool SetupDiCreateDeviceInfoW(IntPtr set, string name, ref Guid cls, string text, IntPtr parent, int flags, ref DevInfo info);
    [DllImport("setupapi.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    static extern bool SetupDiSetDeviceRegistryPropertyW(IntPtr set, ref DevInfo info, int property, byte[] data, int size);
    [DllImport("setupapi.dll", SetLastError = true)]
    static extern bool SetupDiCallClassInstaller(int function, IntPtr set, ref DevInfo info);
    [DllImport("setupapi.dll")]
    static extern bool SetupDiDestroyDeviceInfoList(IntPtr set);
    [DllImport("newdev.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    static extern bool UpdateDriverForPlugAndPlayDevicesW(IntPtr parent, string id, string inf, int flags, out bool reboot);
    static void Check(bool ok, string step) {
        if (!ok) { int code = Marshal.GetLastWin32Error(); throw new Exception(step + ": " + new Win32Exception(code).Message + " (0x" + code.ToString("X") + ")"); }
    }
    public static bool Install(string id, string inf) {
        Guid cls = new Guid("4D36E968-E325-11CE-BFC1-08002BE10318");
        IntPtr set = SetupDiCreateDeviceInfoList(ref cls, IntPtr.Zero);
        Check(set != new IntPtr(-1), "lista");
        try {
            DevInfo info = new DevInfo();
            info.Size = Marshal.SizeOf(typeof(DevInfo));
            Check(SetupDiCreateDeviceInfoW(set, "Display", ref cls, null, IntPtr.Zero, 1, ref info), "crear");
            byte[] ids = Encoding.Unicode.GetBytes(id + "\0\0");
            Check(SetupDiSetDeviceRegistryPropertyW(set, ref info, 1, ids, ids.Length), "identificar");
            Check(SetupDiCallClassInstaller(0x19, set, ref info), "registrar");
            bool reboot;
            bool ok = UpdateDriverForPlugAndPlayDevicesW(IntPtr.Zero, id, inf, 1, out reboot);
            int code = Marshal.GetLastWin32Error();
            if (!ok) {
                // Do not leave a device without a driver behind.
                SetupDiCallClassInstaller(0x05, set, ref info);
                throw new Exception("driver: " + new Win32Exception(code).Message + " (0x" + code.ToString("X") + ")");
            }
            return reboot;
        } finally { SetupDiDestroyDeviceInfoList(set); }
    }
}
"@
        $reboot = [RootDevice]::Install($hardwareId, (Join-Path $work "MttVDD.inf"))
        Write-Step "driver instalado (pide reiniciar: $reboot)"
        Write-Step "FIN ok"
    } finally {
        Remove-Item -LiteralPath $work -Recurse -Force
    }
} catch {
    Write-Step "FIN error: $($_.Exception.Message)"
    exit 1
}
