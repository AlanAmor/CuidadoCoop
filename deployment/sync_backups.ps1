$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$destination = 'C:\RespaldosAzulCoop'
$key = 'C:\Users\pc\Desktop\Proyectos\lightsail-prod-01.pem'
$knownHosts = Join-Path $env:LOCALAPPDATA 'CuidadoCoop\lightsail_known_hosts'
$ssh = Join-Path $env:WINDIR 'System32\OpenSSH\ssh.exe'
$tar = Join-Path $env:WINDIR 'System32\tar.exe'
$log = Join-Path $env:LOCALAPPDATA 'CuidadoCoop\backup-sync.log'
$pattern = '^\d{8}T\d{6}Z-[0-9a-f]{40}$'

function Invoke-BackupServer {
    param([string]$Action, [string]$Id, [string]$OutputPath)

    if ($Action -notin @('list', 'export', 'ack', 'sync-failed')) { throw 'Invalid server action.' }
    if ($Action -in @('export', 'ack') -and $Id -notmatch $pattern) { throw 'Invalid backup identifier.' }
    $args = '-o BatchMode=yes -o StrictHostKeyChecking=yes -o HostKeyAlias=18.117.99.131 ' +
        '-o ConnectTimeout=15 -o ServerAliveInterval=30 -o ServerAliveCountMax=3 ' +
        "-o `"UserKnownHostsFile=$knownHosts`" -o IdentitiesOnly=yes -i `"$key`" " +
        'ubuntu@3.137.19.8 sudo /usr/bin/python3 /usr/local/lib/cuidado-deploy/backup_export.py ' +
        $Action
    if ($Action -in @('export', 'ack')) { $args += " $Id" }
    if ($Action -eq 'ack') {
        $disk = Get-PSDrive -Name C
        $percent = [int][Math]::Floor(100.0 * $disk.Used / ($disk.Used + $disk.Free))
        $args += " $percent"
    }
    $start = New-Object System.Diagnostics.ProcessStartInfo
    $start.FileName = $ssh
    $start.Arguments = $args
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $start.RedirectStandardOutput = $true
    $start.RedirectStandardError = $true
    $process = New-Object System.Diagnostics.Process
    $process.StartInfo = $start
    if (-not $process.Start()) { throw 'Could not start SSH.' }
    $errors = $process.StandardError.ReadToEndAsync()
    try {
        if ($OutputPath) {
            $stream = [System.IO.File]::Open($OutputPath, [System.IO.FileMode]::CreateNew)
            try { $process.StandardOutput.BaseStream.CopyTo($stream) }
            finally { $stream.Dispose() }
            $result = ''
        } else {
            $result = $process.StandardOutput.ReadToEnd()
        }
        $process.WaitForExit()
        $errorText = $errors.GetAwaiter().GetResult()
        if ($process.ExitCode -ne 0) { throw "SSH backup operation failed: $errorText" }
        return $result
    } finally {
        $process.Dispose()
    }
}

function Safe-Name {
    param([string]$Name, [string]$Id)
    $clean = [regex]::Replace($Name, '[\\/:*?"<>|\x00-\x1f]', '_').Trim().TrimEnd('.')
    if ([string]::IsNullOrWhiteSpace($clean)) { $clean = 'Sin nombre' }
    if ($clean.Length -gt 100) { $clean = $clean.Substring(0, 100).TrimEnd(' ', '.') }
    return "$clean - ID $Id"
}

function Get-BackupList {
    $json = Invoke-BackupServer -Action 'list'
    $items = ConvertFrom-Json -InputObject $json
    foreach ($id in $items) {
        if ($id -isnot [string] -or $id -notmatch $pattern) {
            throw 'Invalid backup received from server.'
        }
        Write-Output $id
    }
}

function Sync-One {
    param([string]$Id)
    $final = Join-Path $destination "respaldo-$Id"
    if (Test-Path -LiteralPath $final) {
        $marker = Join-Path $final 'completo.json'
        if (-not (Test-Path -LiteralPath $marker -PathType Leaf)) {
            throw "Existing backup is incomplete: $Id"
        }
        $record = Get-Content -LiteralPath $marker -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($record.backup -ne $Id) { throw "Backup marker does not match: $Id" }
        return
    }
    $partial = Join-Path $destination ('.transfer-' + [guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $partial | Out-Null
    try {
        $package = Join-Path $partial 'transfer.tar'
        Invoke-BackupServer -Action 'export' -Id $Id -OutputPath $package | Out-Null
        & $tar -xf $package -C $partial
        if ($LASTEXITCODE -ne 0) { throw 'Could not extract backup package.' }
        $checksums = Get-Content -LiteralPath (Join-Path $partial 'checksums.json') -Raw -Encoding UTF8 | ConvertFrom-Json
        foreach ($name in @('database.sql.gz', 'legajos.tar.gz', 'metadata.json', 'legajos-index.json')) {
            $file = Join-Path $partial $name
            $actual = (Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash.ToLowerInvariant()
            $expected = $checksums.PSObject.Properties[$name].Value
            if ($actual -ne $expected) { throw "Backup checksum mismatch: $name" }
        }
        & $tar -tzf (Join-Path $partial 'legajos.tar.gz') | Out-Null
        if ($LASTEXITCODE -ne 0) { throw 'Legajo archive is invalid.' }
        $raw = Join-Path $partial '.legajos-originales'
        New-Item -ItemType Directory -Path $raw | Out-Null
        & $tar -xzf (Join-Path $partial 'legajos.tar.gz') -C $raw
        if ($LASTEXITCODE -ne 0) { throw 'Could not extract legajo archive.' }
        $index = Get-Content -LiteralPath (Join-Path $partial 'legajos-index.json') -Raw -Encoding UTF8 | ConvertFrom-Json
        $legajos = Join-Path $partial ("legajos_" + $Id.Substring(0, 16))
        foreach ($kind in @('socios', 'clientes')) {
            $named = Join-Path $legajos $kind
            New-Item -ItemType Directory -Path $named -Force | Out-Null
            foreach ($entry in $index.$kind.PSObject.Properties) {
                if ($entry.Name -notmatch '^\d+$') { throw 'Invalid legajo owner identifier.' }
                $target = Join-Path $named (Safe-Name -Name ([string]$entry.Value) -Id $entry.Name)
                New-Item -ItemType Directory -Path $target | Out-Null
            }
            $source = Join-Path $raw $kind
            if (-not (Test-Path -LiteralPath $source)) { continue }
            foreach ($person in @(Get-ChildItem -LiteralPath $source -Force)) {
                if (-not $person.PSIsContainer -or $person.Name -notmatch '^\d+$' -or
                    ($person.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
                    throw 'Unexpected legajo folder.'
                }
                $entry = $index.$kind.PSObject.Properties[$person.Name]
                $personName = if ($null -eq $entry) { 'Sin nombre' } else { [string]$entry.Value }
                $target = Join-Path $named (Safe-Name -Name $personName -Id $person.Name)
                if (-not (Test-Path -LiteralPath $target)) {
                    New-Item -ItemType Directory -Path $target | Out-Null
                }
                foreach ($file in @(Get-ChildItem -LiteralPath $person.FullName -Force)) {
                    Move-Item -LiteralPath $file.FullName -Destination $target
                }
            }
        }
        Remove-Item -LiteralPath $raw -Recurse -Force
        Remove-Item -LiteralPath $package -Force
        @{ backup = $Id; completed_at = [DateTime]::UtcNow.ToString('o') } |
            ConvertTo-Json | Set-Content -LiteralPath (Join-Path $partial 'completo.json') -Encoding UTF8
        Move-Item -LiteralPath $partial -Destination $final
    } finally {
        if (Test-Path -LiteralPath $partial) { Remove-Item -LiteralPath $partial -Recurse -Force }
    }
}

function Remove-Expired {
    $cutoff = [DateTime]::UtcNow.AddDays(-30)
    foreach ($item in @(Get-ChildItem -LiteralPath $destination -Directory -Force)) {
        if ($item.Name -notmatch '^respaldo-(\d{8}T\d{6}Z-[0-9a-f]{40})$' -or
            ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) { continue }
        $id = $Matches[1]
        $date = [DateTime]::ParseExact($id.Substring(0, 16), "yyyyMMdd'T'HHmmss'Z'",
            [Globalization.CultureInfo]::InvariantCulture,
            [Globalization.DateTimeStyles]::AssumeUniversal).ToUniversalTime()
        $marker = Join-Path $item.FullName 'completo.json'
        if ($date -ge $cutoff -or -not (Test-Path -LiteralPath $marker -PathType Leaf)) { continue }
        $record = Get-Content -LiteralPath $marker -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($record.backup -eq $id) { Remove-Item -LiteralPath $item.FullName -Recurse -Force }
    }
}

$mutex = New-Object System.Threading.Mutex($false, 'Local\CuidadoCoop-BackupSync')
$locked = $false
try {
    try { $locked = $mutex.WaitOne(0) }
    catch [System.Threading.AbandonedMutexException] { $locked = $true }
    if (-not $locked) { throw 'Another backup synchronization is already running.' }
    $backups = @(Get-BackupList)
    foreach ($id in $backups) {
        Sync-One -Id $id
        Invoke-BackupServer -Action 'ack' -Id $id | Out-Null
    }
    Remove-Expired
} catch {
    Add-Content -LiteralPath $log -Encoding UTF8 -Value "$(Get-Date -Format o) Backup sync failed: $($_.Exception.Message)"
    try { Invoke-BackupServer -Action 'sync-failed' | Out-Null }
    catch { Add-Content -LiteralPath $log -Encoding UTF8 -Value "$(Get-Date -Format o) Could not report sync failure." }
    throw
} finally {
    if ($locked) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
}
