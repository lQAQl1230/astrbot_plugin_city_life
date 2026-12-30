param(
    [Parameter(Mandatory=$true)][int64]$TargetHwnd,
    [int]$MaxItems = 30
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
public static class DpiInit {
    [DllImport("user32.dll")]
    public static extern bool SetProcessDpiAwarenessContext(IntPtr ctx);
    public static void Enable() {
        try { SetProcessDpiAwarenessContext(new IntPtr(-4)); } catch {}
    }
}
"@
[DpiInit]::Enable()

try {
    $root = [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]$TargetHwnd)
    if ($null -eq $root) {
        Write-Output (@{ ok = $false; error = "hwnd_not_found"; controls = @() } | ConvertTo-Json -Compress)
        exit 0
    }

    # Wake lazy Chromium/Edge DOM accessibility tree by touching a point inside the window client area.
    try {
        $rr = $root.Current.BoundingRectangle
        if (-not [double]::IsInfinity($rr.Width) -and $rr.Width -gt 80 -and $rr.Height -gt 80) {
            $pt = New-Object System.Windows.Point(($rr.Left + $rr.Width * 0.5), ($rr.Top + $rr.Height * 0.5))
            $null = [System.Windows.Automation.AutomationElement]::FromPoint($pt)
        }
    } catch {}

    $cond = [System.Windows.Automation.Condition]::TrueCondition
    $all = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond)
    $items = @()
    $passwordHit = $false

    foreach ($el in $all) {
        if ($items.Count -ge $MaxItems) { break }
        try {
            $cur = $el.Current
            if ($cur.IsOffscreen) { continue }
            if ($cur.IsPassword) {
                $passwordHit = $true
                continue
            }
        } catch {
            # Fail-closed: if password/visibility state cannot be read, treat as sensitive.
            $passwordHit = $true
            break
        }
        $typeName = $cur.ControlType.ProgrammaticName -replace '^ControlType\.', ''
        if ($typeName -notin @('Button','Edit','Document','MenuItem','TabItem','Hyperlink','CheckBox','ComboBox','ListItem')) {
            continue
        }
        $r = $cur.BoundingRectangle
        if ([double]::IsInfinity($r.Width) -or [double]::IsNaN($r.Width) -or $r.Width -lt 4 -or $r.Height -lt 4) {
            continue
        }
        $cx = [int][math]::Round($r.Left + $r.Width / 2)
        $cy = [int][math]::Round($r.Top + $r.Height / 2)
        $name = if ($cur.Name) { $cur.Name } else { "" }
        if ($name.Length -gt 60) { $name = $name.Substring(0, 60) }
        $items += [PSCustomObject]@{
            type = $typeName
            name = $name
            x = $cx
            y = $cy
            rect = @([int]$r.Left, [int]$r.Top, [int]$r.Right, [int]$r.Bottom)
            enabled = [bool]$cur.IsEnabled
        }
    }

    $out = [PSCustomObject]@{
        ok = $true
        password_detected = $passwordHit
        count = $items.Count
        controls = $items
    }
    Write-Output ($out | ConvertTo-Json -Depth 4 -Compress)
} catch {
    $err = [PSCustomObject]@{
        ok = $false
        error = $_.Exception.Message
        controls = @()
    }
    Write-Output ($err | ConvertTo-Json -Compress)
}
