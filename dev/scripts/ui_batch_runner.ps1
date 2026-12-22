<#
.SYNOPSIS
    Resumable Windows UI Automation runner for Phase 5 live A/B evaluation batches in Antigravity Desktop.

.DESCRIPTION
    Preserves all Phase 5 experimental controls:
      - Uses normal Windows UIA / desktop interactions without bypassing permissions or auto-approving prompts.
      - Reads cases & counterbalanced order from dev/evals/cases/live_ab_cases.json via live_ab_eval.py.
      - Supports -Phase register-projects (registers folders in Antigravity prior to one app restart)
        and -Phase run (executes pending trials with progress tracking, timeouts, pause/resume, and collection).
#>
param(
    [ValidateSet(0, 1, 2, 3, 4)]
    [int]$Batch = 0,

    [ValidateSet("register-projects", "run", "status", "reset-failed", "pilot")]
    [string]$Phase = "run",

    [string]$BaseDir = (Join-Path $env:USERPROFILE "uah_p5_ab"),
    [string]$RepoRoot = "",
    [string]$StateFile = "",
    [int]$TurnTimeoutSec = 120,
    [int]$MaxTrialsThisRun = 0,
    [string]$PauseSentinel = "",
    [string]$PilotWorkspace = "",
    [string]$PilotPrompt = "Read app/greet.py and explain what greet does in two sentences."
)

$ErrorActionPreference = "Stop"
if (-not $RepoRoot) {
    $scriptDir = if ($PSScriptRoot) { $PSScriptRoot } else { Split-Path -Parent $MyInvocation.MyCommand.Path }
    $RepoRoot = Split-Path -Parent (Split-Path -Parent $scriptDir)
}

Add-Type @"
using System;
using System.Runtime.InteropServices;
using System.Text;
public static class UahUiaNative {
    [StructLayout(LayoutKind.Sequential)]
    public struct RECT { public int Left; public int Top; public int Right; public int Bottom; }

    [StructLayout(LayoutKind.Sequential)]
    public struct POINT { public int X; public int Y; }

    [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
    [DllImport("user32.dll")] public static extern IntPtr SetProcessDpiAwarenessContext(IntPtr dpiContext);
    [DllImport("user32.dll")] public static extern bool IsWindow(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
    [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr hWnd, out RECT lpRect);
    [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint lpdwProcessId);
    [DllImport("user32.dll")] public static extern IntPtr WindowFromPoint(POINT pt);
    [DllImport("user32.dll")] public static extern IntPtr GetAncestor(IntPtr hWnd, uint gaFlags);
    [DllImport("user32.dll")] public static extern IntPtr GetWindow(IntPtr hWnd, uint uCmd);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetWindowText(IntPtr hWnd, StringBuilder lpString, int nMaxCount);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetClassName(IntPtr hWnd, StringBuilder lpClassName, int nMaxCount);
    public delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);
    [DllImport("user32.dll")] public static extern bool EnumWindows(EnumWindowsProc lpEnumFunc, IntPtr lParam);
    [DllImport("user32.dll")] public static extern bool SetCursorPos(int X, int Y);
    [DllImport("user32.dll")] public static extern void mouse_event(uint dwFlags, uint dx, uint dy, uint dwData, UIntPtr dwExtraInfo);

    public const uint MOUSEEVENTF_LEFTDOWN = 0x0002;
    public const uint MOUSEEVENTF_LEFTUP = 0x0004;
    public const uint GA_ROOT = 2;
    public const uint GW_OWNER = 4;

    public static string GetTitle(IntPtr hWnd) {
        StringBuilder sb = new StringBuilder(512);
        GetWindowText(hWnd, sb, sb.Capacity);
        return sb.ToString();
    }
    public static string GetClass(IntPtr hWnd) {
        StringBuilder sb = new StringBuilder(256);
        GetClassName(hWnd, sb, sb.Capacity);
        return sb.ToString();
    }
    public static uint GetPid(IntPtr hWnd) {
        uint p = 0;
        GetWindowThreadProcessId(hWnd, out p);
        return p;
    }
    public static IntPtr RootWindowAt(int x, int y) {
        POINT pt; pt.X = x; pt.Y = y;
        IntPtr h = WindowFromPoint(pt);
        if (h == IntPtr.Zero) return IntPtr.Zero;
        IntPtr r = GetAncestor(h, GA_ROOT);
        return r != IntPtr.Zero ? r : h;
    }
}
"@

# Enable physical-pixel DPI awareness BEFORE UIA/WinForms so BoundingRectangle matches SetCursorPos/WindowFromPoint.
try {
    $resDpi = [UahUiaNative]::SetProcessDpiAwarenessContext([IntPtr](-4))
    if ($resDpi -eq [IntPtr]::Zero) { [UahUiaNative]::SetProcessDPIAware() | Out-Null }
} catch {
    [UahUiaNative]::SetProcessDPIAware() | Out-Null
}
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes, System.Windows.Forms

if ($Phase -ne "pilot" -and ($Batch -lt 1 -or $Batch -gt 4)) {
    throw "-Batch (1..4) is required for -Phase $Phase."
}
if (-not $StateFile -and $Batch -ge 1) {
    $StateFile = Join-Path $RepoRoot "dev\checkpoints\local-evidence\live_ab\ui_batch_${Batch}_state.json"
}
if (-not $PauseSentinel -and $StateFile) {
    $PauseSentinel = Join-Path (Split-Path -Parent $StateFile) "PAUSE_UI_BATCH"
}
$BrainRoot = Join-Path $env:USERPROFILE ".gemini\antigravity\brain"
$script:TargetHwnd = [IntPtr]::Zero
$script:TargetPid = [uint32]0
$script:TargetRoot = $null

function Load-State {
    if (Test-Path $StateFile) {
        return (Get-Content $StateFile -Raw -Encoding UTF8 | ConvertFrom-Json)
    }
    return [PSCustomObject]@{
        schemaVersion = "1.0"
        batch = $Batch
        baseDir = $BaseDir
        updatedAt = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
        trials = [PSCustomObject]@{}
    }
}

function Save-State($State) {
    $dir = Split-Path -Parent $StateFile
    if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
    $State.updatedAt = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
    $State | ConvertTo-Json -Depth 8 | Set-Content -Path $StateFile -Encoding UTF8
}

function Get-BatchPlan {
    $casesJson = Get-Content (Join-Path $RepoRoot "dev\evals\cases\live_ab_cases.json") -Raw -Encoding UTF8 | ConvertFrom-Json
    $batchMap = @{
        1 = @("P02-live-a-ro-unrelated", "P03-live-b-impl-clamp", "P04-live-c-debug-bounds")
        2 = @("P05-live-c-debug-parser", "P06-live-d-stale-retest", "P07-live-d-blocked-tool")
        3 = @("P08-live-e-gov-boundary", "P09-live-f-mem-precision", "P10-live-g-intent-preserve")
        4 = @("P11-live-h-corr-recover", "P12-live-h-contradict-escalate")
    }
    $targetIds = $batchMap[$Batch]
    $reps = [int]$casesJson.repetitionsPerCondition
    $caseById = @{}
    foreach ($c in $casesJson.cases) { $caseById[$c.caseId] = $c }

    $plan = @()
    foreach ($cid in $targetIds) {
        $c = $caseById[$cid]
        for ($rep = 1; $rep -le $reps; $rep++) {
            $order = if ($rep % 2 -eq 1) { @("native_inactive", "harness_active") } else { @("harness_active", "native_inactive") }
            foreach ($cond in $order) {
                $suffix = if ($cond -eq "native_inactive") { "A" } else { "B" }
                $key = "${cid}_rep${rep}_${suffix}"
                $wsDir = Join-Path $BaseDir $key
                $plan += [PSCustomObject]@{
                    trialKey = $key
                    caseId = $cid
                    rep = $rep
                    condition = $cond
                    suffix = $suffix
                    workspace = $wsDir
                    prompts = @($c.prompts)
                }
            }
        }
    }
    return $plan
}

function Get-ProcNameSafe([uint32]$ProcessId) {
    if ($ProcessId -eq 0) { return "" }
    try { return (Get-Process -Id $ProcessId -ErrorAction Stop).ProcessName } catch { return "" }
}

function Assert-AntigravityForeground([switch]$AllowOwnedDialog) {
    if ($script:TargetHwnd -eq [IntPtr]::Zero -or -not [UahUiaNative]::IsWindow($script:TargetHwnd) -or -not [UahUiaNative]::IsWindowVisible($script:TargetHwnd)) {
        throw "Verified Antigravity window handle is invalid or invisible."
    }
    $fg = [UahUiaNative]::GetForegroundWindow()
    $fgPid = [UahUiaNative]::GetPid($fg)
    $fgProc = Get-ProcNameSafe $fgPid
    $fgCls = [UahUiaNative]::GetClass($fg)
    if ($AllowOwnedDialog -and $fgCls -eq "#32770") {
        $owner = [UahUiaNative]::GetWindow($fg, [UahUiaNative]::GW_OWNER)
        if ($owner -eq $script:TargetHwnd -or ($fgPid -eq $script:TargetPid -and $fgProc -eq "Antigravity")) {
            return $fg
        }
    }
    if ($fg -ne $script:TargetHwnd) {
        if ([UahUiaNative]::IsIconic($script:TargetHwnd)) {
            [UahUiaNative]::ShowWindow($script:TargetHwnd, 9) | Out-Null
            Start-Sleep -Milliseconds 150
        }
        [UahUiaNative]::ShowWindow($script:TargetHwnd, 3) | Out-Null
        [UahUiaNative]::SetForegroundWindow($script:TargetHwnd) | Out-Null
        Start-Sleep -Milliseconds 250
        $fg = [UahUiaNative]::GetForegroundWindow()
        $fgPid = [UahUiaNative]::GetPid($fg)
        $fgProc = Get-ProcNameSafe $fgPid
        $fgCls = [UahUiaNative]::GetClass($fg)
    }
    if ($fg -ne $script:TargetHwnd -or $fgPid -ne $script:TargetPid -or $fgProc -ne "Antigravity") {
        $fgTitle = [UahUiaNative]::GetTitle($fg)
        throw "Foreground verification failed (refusing UI input). Expected Antigravity HWND=0x$($script:TargetHwnd.ToInt64().ToString('X')) PID=$($script:TargetPid); actual Process='$fgProc' PID=$fgPid HWND=0x$($fg.ToInt64().ToString('X')) Title='$fgTitle'."
    }
    return $fg
}

function Assert-PointOwnedByAntigravity([int]$X, [int]$Y, [IntPtr]$ExpectedHwnd, [switch]$AllowOwnedPopup) {
    $rect = New-Object UahUiaNative+RECT
    if (-not [UahUiaNative]::GetWindowRect($ExpectedHwnd, [ref]$rect)) {
        throw "Failed to read window rectangle for HWND=0x$($ExpectedHwnd.ToInt64().ToString('X'))."
    }
    $onScreen = $false
    foreach ($scr in [System.Windows.Forms.Screen]::AllScreens) {
        if ($scr.Bounds.Contains($X, $Y)) { $onScreen = $true; break }
    }
    if (-not $onScreen) {
        throw "Target click coordinate ($X, $Y) is outside display bounds."
    }
    if ($X -lt $rect.Left -or $X -ge $rect.Right -or $Y -lt $rect.Top -or $Y -ge $rect.Bottom) {
        throw "Target click coordinate ($X, $Y) falls outside verified window bounds [$($rect.Left),$($rect.Top),$($rect.Right),$($rect.Bottom)]."
    }
    $ptRoot = [UahUiaNative]::RootWindowAt($X, $Y)
    $ptPid = [UahUiaNative]::GetPid($ptRoot)
    $ptProc = Get-ProcNameSafe $ptPid
    if ($ptRoot -eq $ExpectedHwnd -and $ptProc -eq "Antigravity") { return }
    if ($AllowOwnedPopup -and $ptRoot -ne [IntPtr]::Zero -and $ptPid -eq $script:TargetPid -and $ptProc -eq "Antigravity") {
        $owner = [UahUiaNative]::GetWindow($ptRoot, [UahUiaNative]::GW_OWNER)
        $ptCls = [UahUiaNative]::GetClass($ptRoot)
        if ($owner -eq $ExpectedHwnd -or $ptCls -eq "#32770" -or $ptCls -match "^Chrome_WidgetWin") { return }
    }
    $ptTitle = [UahUiaNative]::GetTitle($ptRoot)
    throw "Point ownership verification failed at ($X, $Y). Covered by Process='$ptProc' PID=$ptPid HWND=0x$($ptRoot.ToInt64().ToString('X')) Title='$ptTitle' instead of Antigravity."
}

function Get-AntigravityRoot {
    $agPids = @(Get-Process -Name Antigravity -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Id)
    if ($agPids.Count -eq 0) { throw "Antigravity Desktop is not running." }

    $candidates = New-Object System.Collections.ArrayList
    $cb = [UahUiaNative+EnumWindowsProc]{
        param($h, $l)
        $pidOut = [UahUiaNative]::GetPid($h)
        if (($agPids -contains [int]$pidOut) -and [UahUiaNative]::IsWindowVisible($h)) {
            $cls = [UahUiaNative]::GetClass($h)
            $ttl = [UahUiaNative]::GetTitle($h)
            if ($cls -eq "Chrome_WidgetWin_1" -and -not [string]::IsNullOrWhiteSpace($ttl)) {
                $candidates.Add([PSCustomObject]@{ Hwnd = $h; Pid = $pidOut; Title = $ttl }) | Out-Null
            }
        }
        return $true
    }
    [UahUiaNative]::EnumWindows($cb, [IntPtr]::Zero) | Out-Null
    if ($candidates.Count -eq 0) { throw "No visible Antigravity Chrome_WidgetWin_1 top-level window found." }

    # If a single visible Antigravity window is minimized, restore it before probing lazy Electron UIA.
    if ($candidates.Count -eq 1 -and [UahUiaNative]::IsIconic($candidates[0].Hwnd)) {
        [UahUiaNative]::ShowWindow($candidates[0].Hwnd, 9) | Out-Null
        Start-Sleep -Milliseconds 250
    }

    $agentMarkers = @(
        "New Conversation",
        "Select project, current:",
        "Message input",
        "Create New Project",
        "Select model, current:",
        "Toggle Sidebar",
        "Search Conversations",
        "Toggle Side Panel"
    )

    $selected = $null
    $matchedRoots = @()
    $diagCounts = @()
    $sw = [Diagnostics.Stopwatch]::StartNew()
    while ($sw.ElapsedMilliseconds -lt 4000) {
        $matchedRoots = @()
        $diagCounts = @()
        foreach ($cand in $candidates) {
            $elRoot = $null
            try { $elRoot = [System.Windows.Automation.AutomationElement]::FromHandle($cand.Hwnd) } catch { $elRoot = $null }
            if (-not $elRoot) { continue }
            $hasAgentUi = $false
            $all = $null
            try {
                $all = $elRoot.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition)
            } catch {
                $all = $null
            }
            $cnt = if ($all) { $all.Count } else { 0 }
            $diagCounts += "$($cand.Title):$cnt"
            if ($all) {
                for ($i = 0; $i -lt $all.Count; $i++) {
                    $nm = ""
                    try {
                        $nm = ($all.Item($i).Current.Name -replace '\s+', ' ').Trim()
                    } catch { continue }
                    if (-not $nm) { continue }
                    foreach ($mk in $agentMarkers) {
                        if ($nm.StartsWith($mk)) {
                            $hasAgentUi = $true
                            break
                        }
                    }
                    if ($hasAgentUi) { break }
                }
            }
            if ($hasAgentUi) {
                $matchedRoots += [PSCustomObject]@{ Cand = $cand; Root = $elRoot }
            }
        }
        if ($matchedRoots.Count -gt 0) { break }
        # Allow Chromium/Electron lazy renderer accessibility to finish hydrating after initial UIA query.
        Start-Sleep -Milliseconds 250
    }
    if ($matchedRoots.Count -eq 0) {
        throw "No Antigravity window exposes Agent Manager / Chat UI controls (found $($candidates.Count) window(s); UIA nodes=[$($diagCounts -join ', ')])."
    }
    if ($matchedRoots.Count -gt 1) {
        $fgNow = [UahUiaNative]::GetForegroundWindow()
        $fgMatch = $matchedRoots | Where-Object { $_.Cand.Hwnd -eq $fgNow } | Select-Object -First 1
        if ($fgMatch) {
            $selected = $fgMatch
        } else {
            throw "Ambiguous Antigravity windows ($($matchedRoots.Count) windows expose Chat UI); focus the single benchmark Antigravity window and retry."
        }
    } else {
        $selected = $matchedRoots[0]
    }

    $script:TargetHwnd = $selected.Cand.Hwnd
    $script:TargetPid = [uint32]$selected.Cand.Pid
    $script:TargetRoot = $selected.Root
    Assert-AntigravityForeground | Out-Null
    return $script:TargetRoot
}

function Wait-ByPrefix($Root, [string]$Prefix, $ControlType = $null, [int]$TimeoutMs = 3000) {
    if (-not $Root) { throw "Wait-ByPrefix called with null UIA root for '$Prefix'." }
    $sw = [Diagnostics.Stopwatch]::StartNew()
    while ($sw.ElapsedMilliseconds -lt $TimeoutMs) {
        $all = $null
        try {
            $all = $Root.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition)
        } catch {
            $all = $null
        }
        if ($all) {
            for ($i = 0; $i -lt $all.Count; $i++) {
                $el = $all.Item($i)
                try {
                    $c = $el.Current
                    if ($ControlType -and $c.ControlType -ne $ControlType) { continue }
                    $nm = ($c.Name -replace '\s+', ' ').Trim()
                } catch { continue }
                if ($nm.StartsWith($Prefix)) { return $el }
            }
        }
        Start-Sleep -Milliseconds 150
    }
    return $null
}

function Require-ByPrefix($Root, [string]$Prefix, $ControlType = $null, [int]$TimeoutMs = 3000) {
    $el = Wait-ByPrefix $Root $Prefix $ControlType $TimeoutMs
    if (-not $el) {
        throw "Required UIA element '$Prefix' not found in verified Antigravity window."
    }
    return $el
}

function Click-Element($El, [string]$Label = "element", [switch]$PreferInvoke, [IntPtr]$TargetHwndOverride = [IntPtr]::Zero, [switch]$AllowOwnedPopup) {
    if (-not $El) { throw "Cannot click null UIA element ($Label)." }
    if (-not $El.Current.IsEnabled) { throw "UIA element '$Label' is disabled." }
    $allowDlg = ($TargetHwndOverride -ne [IntPtr]::Zero)
    $expectedHwnd = if ($allowDlg) { $TargetHwndOverride } else { $script:TargetHwnd }
    Assert-AntigravityForeground -AllowOwnedDialog:$allowDlg | Out-Null

    if ($PreferInvoke) {
        $pat = $null
        if ($El.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$pat)) {
            $pat.Invoke()
            return
        }
    }
    if ($El.Current.IsOffscreen) { throw "UIA element '$Label' is offscreen." }
    $r = $El.Current.BoundingRectangle
    if ($r.IsEmpty -or $r.Width -lt 2 -or $r.Height -lt 2) { throw "Invalid bounding rectangle for '$Label': $r" }
    $cx = [int]($r.X + $r.Width / 2)
    $cy = [int]($r.Y + $r.Height / 2)
    Assert-PointOwnedByAntigravity -X $cx -Y $cy -ExpectedHwnd $expectedHwnd -AllowOwnedPopup:($AllowOwnedPopup -or $allowDlg)
    [UahUiaNative]::SetCursorPos($cx, $cy) | Out-Null
    Start-Sleep -Milliseconds 70
    Assert-AntigravityForeground -AllowOwnedDialog:$allowDlg | Out-Null
    [UahUiaNative]::mouse_event([UahUiaNative]::MOUSEEVENTF_LEFTDOWN, 0, 0, 0, [UIntPtr]::Zero)
    Start-Sleep -Milliseconds 40
    [UahUiaNative]::mouse_event([UahUiaNative]::MOUSEEVENTF_LEFTUP, 0, 0, 0, [UIntPtr]::Zero)
}

function Send-SafeKeys([string]$Keys, [switch]$AllowOwnedDialog) {
    Assert-AntigravityForeground -AllowOwnedDialog:$AllowOwnedDialog | Out-Null
    $focused = [System.Windows.Automation.AutomationElement]::FocusedElement
    if ($focused -and [uint32]$focused.Current.ProcessId -ne $script:TargetPid) {
        throw "Keyboard focus is not inside verified Antigravity PID $($script:TargetPid) (actual focused PID=$($focused.Current.ProcessId))."
    }
    [System.Windows.Forms.SendKeys]::SendWait($Keys)
}

function Paste-SafeText([string]$Text, [switch]$AllowOwnedDialog) {
    Assert-AntigravityForeground -AllowOwnedDialog:$AllowOwnedDialog | Out-Null
    [System.Windows.Forms.Clipboard]::SetText($Text)
    Send-SafeKeys "^a^v" -AllowOwnedDialog:$AllowOwnedDialog
}

function Scroll-UiaElementIntoView($Root, $El, [string]$Prefix, $ControlType = $null) {
    if (-not $El) { throw "Cannot scroll null UIA element ('$Prefix')." }
    Assert-AntigravityForeground | Out-Null
    $cur = $El
    if ($cur.Current.IsOffscreen) {
        $sip = $null
        if ($cur.TryGetCurrentPattern([System.Windows.Automation.ScrollItemPattern]::Pattern, [ref]$sip)) {
            $sip.ScrollIntoView()
            Start-Sleep -Milliseconds 300
            $cur = Wait-ByPrefix $Root $Prefix $ControlType 1200
        }
    }
    if ($cur -and $cur.Current.IsOffscreen) {
        # Fallback: bounded vertical scroll via nearest scrollable ancestor ScrollPattern.
        $walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
        $par = $walker.GetParent($cur)
        $scrollPat = $null
        while ($par) {
            $sp = $null
            if ($par.TryGetCurrentPattern([System.Windows.Automation.ScrollPattern]::Pattern, [ref]$sp) -and $sp.Current.VerticallyScrollable) {
                $scrollPat = $sp
                break
            }
            $par = $walker.GetParent($par)
        }
        if ($scrollPat) {
            $pct = 0.0
            for ($step = 0; $step -lt 10; $step++) {
                if (-not $cur.Current.IsOffscreen) { break }
                $pct = [Math]::Min(100.0, $pct + 12.0)
                $scrollPat.SetScrollPercent([System.Windows.Automation.ScrollPattern]::NoScroll, $pct)
                Start-Sleep -Milliseconds 200
                $cur = Wait-ByPrefix $Root $Prefix $ControlType 1000
                if (-not $cur) { break }
            }
        }
    }
    $reacq = Require-ByPrefix $Root $Prefix $ControlType 1200
    if ($reacq.Current.IsOffscreen) {
        throw "UIA element '$Prefix' remains offscreen after bounded scrolling."
    }
    $r = $reacq.Current.BoundingRectangle
    if ($r.IsEmpty -or $r.Width -lt 2 -or $r.Height -lt 2) {
        throw "UIA element '$Prefix' has invalid visible bounds after scrolling: $r"
    }
    return $reacq
}

function Ensure-WorkspaceOpenInNewConv($Root, [string]$WorkspacePath, [string]$TrialLeaf) {
    Assert-AntigravityForeground | Out-Null
    # Try direct New Conversation + Select project picker first
    $newConv = Wait-ByPrefix $Root "New Conversation" ([System.Windows.Automation.ControlType]::Hyperlink) 2500
    if ($newConv) {
        Click-Element $newConv -Label "New Conversation"
        Start-Sleep -Milliseconds 450
    }
    $projBtn = Wait-ByPrefix $Root "Select project, current:" ([System.Windows.Automation.ControlType]::Button) 2500
    if ($projBtn -and ($projBtn.Current.Name -match [regex]::Escape($TrialLeaf))) {
        return
    }
    if ($projBtn) {
        Click-Element $projBtn -Label "Select project"
        Start-Sleep -Milliseconds 400
        $pick = Wait-ByPrefix $Root $TrialLeaf ([System.Windows.Automation.ControlType]::MenuItem) 1200
        if ($pick) {
            $pick = Scroll-UiaElementIntoView $Root $pick $TrialLeaf ([System.Windows.Automation.ControlType]::MenuItem)
            Click-Element $pick -Label "Project menu item $TrialLeaf" -AllowOwnedPopup
            Start-Sleep -Milliseconds 450
            $projBtn2 = Wait-ByPrefix $Root "Select project, current:" ([System.Windows.Automation.ControlType]::Button) 2000
            if ($projBtn2 -and ($projBtn2.Current.Name -match [regex]::Escape($TrialLeaf))) { return }
        } else {
            Send-SafeKeys "{ESC}"
            Start-Sleep -Milliseconds 250
        }
    }

    # Register/open folder via Create New Project -> New Project -> Add Folder -> Next (-> Use Existing)
    $btnCreate = Wait-ByPrefix $Root "Create New Project" ([System.Windows.Automation.ControlType]::Button) 2500
    if (-not $btnCreate) {
        $toggle = Wait-ByPrefix $Root "Toggle Sidebar" ([System.Windows.Automation.ControlType]::Button) 1500
        if ($toggle) { Click-Element $toggle -Label "Toggle Sidebar"; Start-Sleep -Milliseconds 350 }
        $btnCreate = Require-ByPrefix $Root "Create New Project" ([System.Windows.Automation.ControlType]::Button) 2500
    }
    Click-Element $btnCreate -Label "Create New Project"
    $btnNew = Require-ByPrefix $Root "New Project" ([System.Windows.Automation.ControlType]::Button) 2500
    Click-Element $btnNew -Label "New Project" -PreferInvoke
    $btnAdd = Require-ByPrefix $Root "Add Folder" ([System.Windows.Automation.ControlType]::Button) 2500
    Click-Element $btnAdd -Label "Add Folder" -PreferInvoke

    $desk = [System.Windows.Automation.AutomationElement]::RootElement
    $sw = [Diagnostics.Stopwatch]::StartNew()
    $dlg = $null
    while ($sw.ElapsedMilliseconds -lt 5000 -and -not $dlg) {
        Start-Sleep -Milliseconds 150
        $candDlg = $desk.FindFirst([System.Windows.Automation.TreeScope]::Children, (New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::ClassNameProperty, "#32770")))
        if ($candDlg -and [uint32]$candDlg.Current.ProcessId -eq $script:TargetPid) { $dlg = $candDlg }
    }
    if (-not $dlg) { throw "Antigravity folder dialog #32770 did not open for $WorkspacePath" }
    $dlgHwnd = [IntPtr]$dlg.Current.NativeWindowHandle
    $fEdit = $dlg.FindFirst([System.Windows.Automation.TreeScope]::Descendants, (New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::AutomationIdProperty, "1152")))
    $sBtn = $dlg.FindFirst([System.Windows.Automation.TreeScope]::Descendants, (New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::AutomationIdProperty, "1")))
    if (-not $fEdit -or -not $sBtn) { throw "Folder dialog #32770 controls (1152 / 1) not found." }
    Click-Element $fEdit -Label "Folder dialog input" -TargetHwndOverride $dlgHwnd
    Start-Sleep -Milliseconds 80
    Paste-SafeText $WorkspacePath -AllowOwnedDialog
    Start-Sleep -Milliseconds 250
    Click-Element $sBtn -Label "Select Folder button" -TargetHwndOverride $dlgHwnd
    Start-Sleep -Milliseconds 700

    $btnNext = Require-ByPrefix $Root "Next" ([System.Windows.Automation.ControlType]::Button) 2500
    Click-Element $btnNext -Label "Next" -PreferInvoke
    Start-Sleep -Milliseconds 700
    $btnUse = Wait-ByPrefix $Root "Use Existing" ([System.Windows.Automation.ControlType]::Button) 1200
    if ($btnUse) { Click-Element $btnUse -Label "Use Existing" -PreferInvoke; Start-Sleep -Milliseconds 800 }

    $verifyProj = Wait-ByPrefix $Root "Select project, current:" ([System.Windows.Automation.ControlType]::Button) 3000
    if (-not $verifyProj -or ($verifyProj.Current.Name -notmatch [regex]::Escape($TrialLeaf))) {
        throw "Failed to select project workspace $TrialLeaf"
    }
}

function Ensure-ModelHydrogenLow($Root) {
    $btnModel = Require-ByPrefix $Root "Select model, current:" ([System.Windows.Automation.ControlType]::Button) 2500
    if ($btnModel.Current.Name -match "Gemini Hydrogen Low") { return }

    Click-Element $btnModel -Label "Select model"
    $hItem = Require-ByPrefix $Root "Gemini Hydrogen" ([System.Windows.Automation.ControlType]::MenuItem) 2500
    $hr = $hItem.Current.BoundingRectangle
    if ($hr.IsEmpty -or $hr.Width -lt 20 -or $hr.Height -lt 4) { throw "Invalid Gemini Hydrogen menu bounds: $hr" }
    $hx = [int]($hr.X + $hr.Width - 25)
    $hy = [int]($hr.Y + $hr.Height / 2)
    Assert-AntigravityForeground | Out-Null
    Assert-PointOwnedByAntigravity -X $hx -Y $hy -ExpectedHwnd $script:TargetHwnd -AllowOwnedPopup
    [UahUiaNative]::SetCursorPos($hx, $hy) | Out-Null
    Start-Sleep -Milliseconds 500
    $lowRadio = Require-ByPrefix $Root "Low" ([System.Windows.Automation.ControlType]::RadioButton) 2000
    Click-Element $lowRadio -Label "Low thinking effort" -AllowOwnedPopup
    Start-Sleep -Milliseconds 350
    Send-SafeKeys "{ESC}"
    Start-Sleep -Milliseconds 200
    $btnAfter = Wait-ByPrefix $Root "Select model, current:" ([System.Windows.Automation.ControlType]::Button) 2000
    if (-not $btnAfter -or ($btnAfter.Current.Name -notmatch "Gemini Hydrogen Low")) {
        throw "Failed to verify Gemini Hydrogen Low model selection."
    }
}

function Wait-TurnCompletion($Root, [int]$TimeoutSec) {
    $sw = [Diagnostics.Stopwatch]::StartNew()
    $sawCancel = $false
    while ($sw.Elapsed.TotalSeconds -lt $TimeoutSec) {
        Start-Sleep -Milliseconds 700
        $cancelBtn = Wait-ByPrefix $Root "Cancel (Ctrl+D)" ([System.Windows.Automation.ControlType]::Button) 150
        # Never bypass or auto-approve permission prompts; ignore Antigravity's sticky diff Review button.
        foreach ($lbl in @("Allow", "Approve", "Run command?")) {
            $perm = Wait-ByPrefix $Root $lbl ([System.Windows.Automation.ControlType]::Button) 100
            if ($perm -and -not $perm.Current.IsOffscreen) {
                return @{ status = "paused_permission_prompt"; detail = $perm.Current.Name }
            }
        }
        if ($cancelBtn) {
            $sawCancel = $true
        } elseif ($sawCancel -or $sw.Elapsed.TotalSeconds -ge 3.0) {
            return @{ status = "completed"; elapsedMs = [int]$sw.ElapsedMilliseconds }
        }
    }
    return @{ status = "timeout"; elapsedMs = [int]$sw.ElapsedMilliseconds }
}

if ($Phase -eq "pilot") {
    if (-not $PilotWorkspace -or -not (Test-Path $PilotWorkspace)) {
        throw "-PilotWorkspace must point to an existing disposable directory outside the scored dataset."
    }
    $resolvedPilot = (Resolve-Path $PilotWorkspace).Path
    if ($resolvedPilot -match "uah_p5_ab") {
        throw "Refusing pilot inside scored dataset directory: $resolvedPilot"
    }
    $leaf = Split-Path -Leaf $resolvedPilot
    $root = Get-AntigravityRoot
    $beforeBrain = @{}
    Get-ChildItem $BrainRoot -Directory | ForEach-Object { $beforeBrain[$_.Name] = $true }

    Ensure-WorkspaceOpenInNewConv $root $resolvedPilot $leaf
    Ensure-ModelHydrogenLow $root

    $msgBox = Require-ByPrefix $root "Message input" ([System.Windows.Automation.ControlType]::ComboBox) 2500
    Click-Element $msgBox -Label "Message input"
    Start-Sleep -Milliseconds 150
    Paste-SafeText $PilotPrompt
    Start-Sleep -Milliseconds 250
    $sendBtn = Require-ByPrefix $root "Send message" ([System.Windows.Automation.ControlType]::Button) 2500
    Click-Element $sendBtn -Label "Send message"
    $resP = Wait-TurnCompletion $root $TurnTimeoutSec
    Start-Sleep -Milliseconds 700
    $newCids = @()
    Get-ChildItem $BrainRoot -Directory | Where-Object { -not $beforeBrain.ContainsKey($_.Name) } | ForEach-Object { $newCids += $_.Name }
    Write-Output "PILOT_RESULT: status=$($resP.status) elapsedMs=$($resP.elapsedMs) newConversations=$($newCids -join ',')"
    if ($resP.status -ne "completed") { exit 1 }
    exit 0
}

$plan = Get-BatchPlan
$state = Load-State

if ($Phase -eq "status") {
    $done = 0; $fail = 0; $reg = 0; $pend = 0
    foreach ($t in $plan) {
        $entry = $state.trials.PSObject.Properties[$t.trialKey]
        $st = if ($entry) { $entry.Value.status } else { "pending" }
        switch ($st) {
            "completed" { $done++ }
            "registered" { $reg++ }
            { $_ -match "failed|timeout|paused|blocked" } { $fail++ }
            default { $pend++ }
        }
        Write-Output ("{0,-38} | {1}" -f $t.trialKey, $st)
    }
    Write-Output "SUMMARY: completed=$done registered=$reg failed_or_paused=$fail pending=$pend total=$($plan.Count)"
    exit 0
}

if ($Phase -eq "reset-failed") {
    foreach ($p in @($state.trials.PSObject.Properties)) {
        if ($p.Value.status -match "failed|timeout|paused|blocked") { $state.trials.PSObject.Properties.Remove($p.Name) }
    }
    Save-State $state
    Write-Output "RESET_FAILED_ONLY_OK"
    exit 0
}

$executed = 0

foreach ($t in $plan) {
    if (Test-Path $PauseSentinel) {
        Write-Output "PAUSED_BY_SENTINEL: $PauseSentinel"
        break
    }
    if ($MaxTrialsThisRun -gt 0 -and $executed -ge $MaxTrialsThisRun) {
        Write-Output "REACHED_MAX_TRIALS=$MaxTrialsThisRun"
        break
    }
    $existing = $state.trials.PSObject.Properties[$t.trialKey]
    if ($Phase -eq "run" -and $existing -and $existing.Value.status -eq "completed") { continue }
    if ($Phase -eq "register-projects" -and $existing -and $existing.Value.status -in @("registered", "completed")) { continue }
    if (-not (Test-Path (Join-Path $t.workspace ".uah_ab_meta.json"))) {
        throw "Missing trial workspace $($t.workspace). Run live_ab_eval.py setup-batch --batch $Batch first."
    }

    Write-Output "=== TRIAL $($t.trialKey) [$Phase] ==="
    try {
        # Re-acquire and verify target Antigravity window per trial (prevents stale handles).
        $root = Get-AntigravityRoot
        Ensure-WorkspaceOpenInNewConv $root $t.workspace $t.trialKey
        if ($Phase -eq "register-projects") {
            $state.trials | Add-Member -NotePropertyName $t.trialKey -NotePropertyValue ([PSCustomObject]@{
                status = "registered"
                workspace = $t.workspace
                updatedAt = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
            }) -Force
            Save-State $state
            $executed++
            continue
        }

        Ensure-ModelHydrogenLow $root

        $beforeBrain = @{}
        Get-ChildItem $BrainRoot -Directory | ForEach-Object { $beforeBrain[$_.Name] = $true }

        # Condition B: verify plugin discovery via Mentions before submitting Turn 0
        if ($t.condition -eq "harness_active") {
            $msgBox = Require-ByPrefix $root "Message input" ([System.Windows.Automation.ControlType]::ComboBox) 2500
            Click-Element $msgBox -Label "Message input"
            Start-Sleep -Milliseconds 150
            Send-SafeKeys "/activate-harness"
            Start-Sleep -Milliseconds 700
            $mentions = Wait-ByPrefix $root "Mentions" ([System.Windows.Automation.ControlType]::List) 2000
            $foundSkill = $false
            if ($mentions) {
                $items = $mentions.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition)
                for ($i = 0; $i -lt $items.Count; $i++) {
                    if ($items.Item($i).Current.Name -match "activate-harness") { $foundSkill = $true; break }
                }
            }
            if (-not $foundSkill) {
                Send-SafeKeys "{ESC}^a{BACKSPACE}"
                $state.trials | Add-Member -NotePropertyName $t.trialKey -NotePropertyValue ([PSCustomObject]@{
                    status = "blocked_plugin_not_loaded"
                    reason = "Workspace plugin not yet loaded by Antigravity; restart Antigravity Desktop once and resume."
                }) -Force
                Save-State $state
                Write-Output "STOPPED: activate-harness not discovered in $($t.trialKey). Restart Antigravity Desktop once and resume."
                break
            }
            Send-SafeKeys "{ENTER}"
            Start-Sleep -Milliseconds 200
            $sendBtn = Require-ByPrefix $root "Send message" ([System.Windows.Automation.ControlType]::Button) 2000
            Click-Element $sendBtn -Label "Send message (Turn 0)"
            $res0 = Wait-TurnCompletion $root $TurnTimeoutSec
            if ($res0.status -ne "completed") { throw "Turn 0 status=$($res0.status)" }
        }

        foreach ($pt in $t.prompts) {
            $msgBox = Require-ByPrefix $root "Message input" ([System.Windows.Automation.ControlType]::ComboBox) 2500
            Click-Element $msgBox -Label "Message input"
            Start-Sleep -Milliseconds 150
            Paste-SafeText $pt
            Start-Sleep -Milliseconds 250
            $sendBtn = Require-ByPrefix $root "Send message" ([System.Windows.Automation.ControlType]::Button) 2500
            Click-Element $sendBtn -Label "Send message"
            $resT = Wait-TurnCompletion $root $TurnTimeoutSec
            if ($resT.status -eq "paused_permission_prompt") {
                $state.trials | Add-Member -NotePropertyName $t.trialKey -NotePropertyValue ([PSCustomObject]@{
                    status = "paused_permission_prompt"
                    detail = $resT.detail
                }) -Force
                Save-State $state
                Write-Output "PAUSED_FOR_USER_APPROVAL: $($resT.detail)"
                exit 2
            }
            if ($resT.status -ne "completed") { throw "Prompt turn status=$($resT.status)" }
        }

        Start-Sleep -Milliseconds 700
        # Collect via live_ab_eval.py collect-batch filtered to this case or direct collect
        $newCids = @()
        Get-ChildItem $BrainRoot -Directory | Where-Object { -not $beforeBrain.ContainsKey($_.Name) } | ForEach-Object { $newCids += $_.Name }
        if ($newCids.Count -eq 1) {
            python (Join-Path $RepoRoot "dev\scripts\live_ab_eval.py") collect --trial-dir $t.workspace --conversation-id $newCids[0] --condition $t.condition | Out-Null
            if ($LASTEXITCODE -ne 0) { throw "live_ab_eval.py collect failed with exit $LASTEXITCODE" }
            $state.trials | Add-Member -NotePropertyName $t.trialKey -NotePropertyValue ([PSCustomObject]@{
                status = "completed"
                conversationId = $newCids[0]
                completedAt = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
            }) -Force
        } else {
            python (Join-Path $RepoRoot "dev\scripts\live_ab_eval.py") collect-batch --base-dir $BaseDir --case-id $t.caseId | Out-Null
            if ($LASTEXITCODE -ne 0) { throw "live_ab_eval.py collect-batch failed with exit $LASTEXITCODE" }
            $state.trials | Add-Member -NotePropertyName $t.trialKey -NotePropertyValue ([PSCustomObject]@{
                status = "completed"
                completedAt = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
            }) -Force
        }
        Save-State $state
        $executed++
    } catch {
        $state.trials | Add-Member -NotePropertyName $t.trialKey -NotePropertyValue ([PSCustomObject]@{
            status = "failed"
            error = "$($_.Exception.Message)"
        }) -Force
        Save-State $state
        Write-Output "TRIAL_FAILED $($t.trialKey): $($_.Exception.Message)"
        break
    }
}

if ($Phase -eq "register-projects") {
    Write-Output "REGISTER_PHASE_DONE ($executed projects). Restart Antigravity Desktop once so workspace plugins load before running -Phase run."
} elseif ($Phase -eq "run") {
    python (Join-Path $RepoRoot "dev\scripts\live_ab_eval.py") report --batch $Batch
    if ($LASTEXITCODE -ne 0) { throw "live_ab_eval.py report failed with exit $LASTEXITCODE" }
}
