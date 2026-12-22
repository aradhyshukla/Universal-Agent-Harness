<#
.SYNOPSIS
    Safe Windows UI Automation cleanup for disposable Antigravity sidebar project entries.

.DESCRIPTION
    Uses the verified supported Antigravity Settings UI flow:
      Settings -> Projects -> Show All -> <projectName> -> Verify Header "<projectName> Edit project name"
      -> Scroll to "Delete Project" -> Click "Delete Project" -> Confirm "Delete" in "Delete Project" dialog.

    Never modifies ~/.gemini/config/projects/ or internal Antigravity databases directly.
    Defaults to -DryRun so no deletion occurs without explicit -Execute.
#>
param(
    [switch]$Execute,
    [switch]$IncludeP01,
    [switch]$IncludePilot,
    [int]$MaxCount = 0,
    [string]$PauseSentinel = ""
)

$ErrorActionPreference = "Stop"

Add-Type @"
using System;
using System.Runtime.InteropServices;
using System.Text;
public static class UahProjCleanupNative {
    [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left, Top, Right, Bottom; }
    [StructLayout(LayoutKind.Sequential)] public struct POINT { public int X, Y; }
    [DllImport("user32.dll")] public static extern IntPtr SetProcessDpiAwarenessContext(IntPtr dpiContext);
    [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
    [DllImport("user32.dll")] public static extern bool IsWindow(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
    [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr hWnd, out RECT lpRect);
    [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint pid);
    [DllImport("user32.dll")] public static extern IntPtr WindowFromPoint(POINT pt);
    [DllImport("user32.dll")] public static extern IntPtr GetAncestor(IntPtr hWnd, uint gaFlags);
    [DllImport("user32.dll")] public static extern bool SetCursorPos(int X, int Y);
    [DllImport("user32.dll")] public static extern void mouse_event(uint dwFlags, uint dx, uint dy, uint dwData, UIntPtr dwExtraInfo);
    public const uint GA_ROOT = 2;
    public static uint GetPid(IntPtr h) { uint p = 0; GetWindowThreadProcessId(h, out p); return p; }
    public static IntPtr RootAt(int x, int y) {
        POINT pt; pt.X = x; pt.Y = y;
        IntPtr h = WindowFromPoint(pt);
        if (h == IntPtr.Zero) return IntPtr.Zero;
        IntPtr r = GetAncestor(h, GA_ROOT);
        return r != IntPtr.Zero ? r : h;
    }
}
"@

try {
    $resDpi = [UahProjCleanupNative]::SetProcessDpiAwarenessContext([IntPtr](-4))
    if ($resDpi -eq [IntPtr]::Zero) { [UahProjCleanupNative]::SetProcessDPIAware() | Out-Null }
} catch {
    [UahProjCleanupNative]::SetProcessDPIAware() | Out-Null
}
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes, System.Windows.Forms

$ProtectedExact = @("Universal-Agent-Harness", "Wallpaper", "study stuffs", "swarm/swarm_board")
$AllowPattern = if ($IncludeP01) { "^P(0[1-9]|1[0-2])-live-" } else { "^P(0[2-9]|1[0-2])-live-" }

function Test-DisposableProjectName([string]$Name) {
    if ([string]::IsNullOrWhiteSpace($Name)) { return $false }
    if ($ProtectedExact -contains $Name) { return $false }
    if ($Name -match $AllowPattern) { return $true }
    if ($IncludePilot -and $Name -eq "pilot_ro_B") { return $true }
    return $false
}

function Assert-TargetForeground([IntPtr]$Hwnd, [uint32]$TargetPid) {
    if ($Hwnd -eq [IntPtr]::Zero -or -not [UahProjCleanupNative]::IsWindow($Hwnd) -or -not [UahProjCleanupNative]::IsWindowVisible($Hwnd)) {
        throw "Antigravity window handle is invalid or invisible."
    }
    if ([UahProjCleanupNative]::IsIconic($Hwnd)) {
        [UahProjCleanupNative]::ShowWindow($Hwnd, 9) | Out-Null
        Start-Sleep -Milliseconds 150
    }
    if ([UahProjCleanupNative]::GetForegroundWindow() -ne $Hwnd) {
        [UahProjCleanupNative]::ShowWindow($Hwnd, 3) | Out-Null
        [UahProjCleanupNative]::SetForegroundWindow($Hwnd) | Out-Null
        Start-Sleep -Milliseconds 250
    }
    $fg = [UahProjCleanupNative]::GetForegroundWindow()
    if ($fg -ne $Hwnd -or [UahProjCleanupNative]::GetPid($fg) -ne $TargetPid) {
        throw "Foreground verification failed; refusing UI input."
    }
}

function Click-Verified($El, [IntPtr]$Hwnd, [uint32]$TargetPid, [string]$Label, [switch]$PreferInvoke) {
    if (-not $El) { throw "Missing UIA element: $Label" }
    if (-not $El.Current.IsEnabled) { throw "UIA element '$Label' is disabled." }
    Assert-TargetForeground $Hwnd $TargetPid
    if ($PreferInvoke) {
        $pat = $null
        if ($El.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$pat)) {
            $pat.Invoke()
            return
        }
    }
    if ($El.Current.IsOffscreen) {
        $sip = $null
        if ($El.TryGetCurrentPattern([System.Windows.Automation.ScrollItemPattern]::Pattern, [ref]$sip)) {
            $sip.ScrollIntoView()
            Start-Sleep -Milliseconds 450
        }
    }
    $r = $El.Current.BoundingRectangle
    if ($El.Current.IsOffscreen -or $r.IsEmpty -or $r.Width -lt 2 -or $r.Height -lt 2) {
        throw "Element '$Label' is offscreen or invalid bounds: $r"
    }
    $cx = [int]($r.X + $r.Width / 2)
    $cy = [int]($r.Y + $r.Height / 2)
    $rootAt = [UahProjCleanupNative]::RootAt($cx, $cy)
    if ($rootAt -ne $Hwnd) {
        throw "Point ownership failed for '$Label' at ($cx,$cy)."
    }
    [UahProjCleanupNative]::SetCursorPos($cx, $cy) | Out-Null
    Start-Sleep -Milliseconds 60
    Assert-TargetForeground $Hwnd $TargetPid
    [UahProjCleanupNative]::mouse_event(0x0002, 0, 0, 0, [UIntPtr]::Zero)
    Start-Sleep -Milliseconds 35
    [UahProjCleanupNative]::mouse_event(0x0004, 0, 0, 0, [UIntPtr]::Zero)
}

function Get-SettingsWindowAndHost {
    $agPids = @(Get-Process -Name Antigravity -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Id)
    if ($agPids.Count -eq 0) { throw "Antigravity Desktop is not running." }
    $root = [System.Windows.Automation.AutomationElement]::RootElement
    $sw = [Diagnostics.Stopwatch]::StartNew()
    $matched = @()
    while ($sw.ElapsedMilliseconds -lt 4000) {
        $matched = @()
        $wins = $root.FindAll([System.Windows.Automation.TreeScope]::Children, [System.Windows.Automation.Condition]::TrueCondition)
        for ($wi = 0; $wi -lt $wins.Count; $wi++) {
            $w = $wins.Item($wi)
            if ($agPids -notcontains [int]$w.Current.ProcessId) { continue }
            if ([string]::IsNullOrWhiteSpace($w.Current.Name)) { continue }
            $sb = $w.FindFirst([System.Windows.Automation.TreeScope]::Descendants, (New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::NameProperty, "Sidebar")))
            $tsb = $w.FindFirst([System.Windows.Automation.TreeScope]::Descendants, (New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::NameProperty, "Toggle Sidebar")))
            if ($sb -or $tsb) { $matched += $w }
        }
        if ($matched.Count -gt 0) { break }
        Start-Sleep -Milliseconds 250
    }
    if ($matched.Count -eq 0) { throw "No Antigravity window with Sidebar/Toggle Sidebar found." }
    if ($matched.Count -gt 1) {
        $fg = [UahProjCleanupNative]::GetForegroundWindow()
        $pick = $matched | Where-Object { [IntPtr]$_.Current.NativeWindowHandle -eq $fg } | Select-Object -First 1
        if (-not $pick) { throw "Multiple Antigravity windows found; focus target window and retry." }
        return $pick
    }
    return $matched[0]
}

$w = Get-SettingsWindowAndHost
$hwnd = [IntPtr]$w.Current.NativeWindowHandle
$tpid = [uint32]$w.Current.ProcessId

# Open Settings -> Show All
$sb = $w.FindFirst([System.Windows.Automation.TreeScope]::Descendants, (New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::NameProperty, "Sidebar")))
if (-not $sb) {
    $tsb = $w.FindFirst([System.Windows.Automation.TreeScope]::Descendants, (New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::NameProperty, "Toggle Sidebar")))
    Click-Verified $tsb $hwnd $tpid "Toggle Sidebar"
    Start-Sleep -Milliseconds 350
    $sb = $w.FindFirst([System.Windows.Automation.TreeScope]::Descendants, (New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::NameProperty, "Sidebar")))
}
$btnSet = $sb.FindFirst([System.Windows.Automation.TreeScope]::Descendants, (New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::NameProperty, "Settings")))
Click-Verified $btnSet $hwnd $tpid "Settings"
Start-Sleep -Milliseconds 450

function Wait-Element($ScopeEl, $Condition, [int]$TimeoutMs = 2500) {
    $sw = [Diagnostics.Stopwatch]::StartNew()
    while ($sw.ElapsedMilliseconds -lt $TimeoutMs) {
        $found = $ScopeEl.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $Condition)
        if ($found) { return $found }
        Start-Sleep -Milliseconds 150
    }
    return $null
}

$swinCond = New-Object System.Windows.Automation.AndCondition(
    (New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::ControlTypeProperty, [System.Windows.Automation.ControlType]::Window)),
    (New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::NameProperty, "Settings"))
)

function Ensure-SettingsProjectsOpen {
    $modal = Wait-Element $w $swinCond 500
    if (-not $modal) {
        $sbLocal = $w.FindFirst([System.Windows.Automation.TreeScope]::Descendants, (New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::NameProperty, "Sidebar")))
        if (-not $sbLocal) {
            $tsbLocal = $w.FindFirst([System.Windows.Automation.TreeScope]::Descendants, (New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::NameProperty, "Toggle Sidebar")))
            if ($tsbLocal) { Click-Verified $tsbLocal $hwnd $tpid "Toggle Sidebar"; Start-Sleep -Milliseconds 350 }
            $sbLocal = $w.FindFirst([System.Windows.Automation.TreeScope]::Descendants, (New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::NameProperty, "Sidebar")))
        }
        $btnSetLocal = $sbLocal.FindFirst([System.Windows.Automation.TreeScope]::Descendants, (New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::NameProperty, "Settings")))
        Click-Verified $btnSetLocal $hwnd $tpid "Settings" -PreferInvoke
        $modal = Wait-Element $w $swinCond 3000
    }
    if (-not $modal) { throw "Settings modal did not open." }
    $projTab = $modal.FindFirst([System.Windows.Automation.TreeScope]::Descendants, (New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::NameProperty, "Projects")))
    if ($projTab) {
        $saCheck = $modal.FindFirst([System.Windows.Automation.TreeScope]::Descendants, (New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::NameProperty, "Show All")))
        if (-not $saCheck) {
            Click-Verified $projTab $hwnd $tpid "Projects tab" -PreferInvoke
            Start-Sleep -Milliseconds 300
        }
    }
    $sa = $modal.FindFirst([System.Windows.Automation.TreeScope]::Descendants, (New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::NameProperty, "Show All")))
    if ($sa) {
        Click-Verified $sa $hwnd $tpid "Show All" -PreferInvoke
        Start-Sleep -Milliseconds 400
    }
    return $modal
}

$deleted = 0
try {
while ($true) {
    if ($PauseSentinel -and (Test-Path $PauseSentinel)) {
        Write-Output "PAUSED_BY_SENTINEL=$PauseSentinel"
        break
    }
    if ($MaxCount -gt 0 -and $deleted -ge $MaxCount) {
        Write-Output "REACHED_MAX_COUNT=$MaxCount"
        break
    }

    $swin = Ensure-SettingsProjectsOpen
    $all = $swin.FindAll([System.Windows.Automation.TreeScope]::Descendants, (New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::ControlTypeProperty, [System.Windows.Automation.ControlType]::Button)))
    $targets = @()
    for ($i = 0; $i -lt $all.Count; $i++) {
        $el = $all.Item($i)
        $nm = $el.Current.Name
        if (Test-DisposableProjectName $nm) { $targets += $el }
    }
    if (-not $Execute) {
        Write-Output "DRY_RUN_MATCHING_DISPOSABLE_PROJECTS=$($targets.Count)"
        $targets | ForEach-Object { Write-Output "  - $($_.Current.Name)" }
        break
    }
    if ($targets.Count -eq 0) {
        Write-Output "NO_MORE_DISPOSABLE_PROJECTS"
        break
    }

    $targetEl = $targets[0]
    $targetName = $targetEl.Current.Name
    Click-Verified $targetEl $hwnd $tpid "Project:$targetName"

    $hdr = Wait-Element $swin (New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::NameProperty, "$targetName Edit project name")) 2500
    if (-not $hdr) { throw "Header mismatch guard triggered for '$targetName'." }

    $delBtn = Wait-Element $swin (New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::NameProperty, "Delete Project")) 2500
    Click-Verified $delBtn $hwnd $tpid "Delete Project" -PreferInvoke

    $dlg = Wait-Element $w (New-Object System.Windows.Automation.AndCondition(
        (New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::ControlTypeProperty, [System.Windows.Automation.ControlType]::Window)),
        (New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::NameProperty, "Delete Project"))
    )) 2500
    if (-not $dlg) { throw "Confirmation dialog did not open for '$targetName'." }
    $confirm = Wait-Element $dlg (New-Object System.Windows.Automation.AndCondition(
        (New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::ControlTypeProperty, [System.Windows.Automation.ControlType]::Button)),
        (New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::NameProperty, "Delete"))
    )) 2500
    Click-Verified $confirm $hwnd $tpid "Confirm Delete" -PreferInvoke
    Start-Sleep -Milliseconds 600
    $deleted++
    Write-Output "DELETED[$deleted]: $targetName"
}
} finally {
    if ([UahProjCleanupNative]::GetForegroundWindow() -eq $hwnd) {
        [System.Windows.Forms.SendKeys]::SendWait("{ESC}")
    }
}
Write-Output "DONE deleted=$deleted execute=$($Execute.IsPresent)"
