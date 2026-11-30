$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$scriptPath = Join-Path (Split-Path $PSScriptRoot -Parent) 'sync_backups.ps1'
$tokens = $null
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($scriptPath, [ref]$tokens, [ref]$errors)
if ($errors.Count -ne 0) { throw 'Transfer script has syntax errors.' }
foreach ($node in $ast.FindAll({ param($x) $x -is [System.Management.Automation.Language.FunctionDefinitionAst] }, $false)) {
    Invoke-Expression $node.Extent.Text
}

$tar = Join-Path $env:WINDIR 'System32\tar.exe'
$testRoot = Join-Path $env:TEMP ('cuidado-sync-test-' + [guid]::NewGuid().ToString('N'))
$destination = Join-Path $testRoot 'destination'
$fixture = Join-Path $testRoot 'fixture'
$script:fixturePackage = Join-Path $testRoot 'fixture.tar'
$id = '20261130T210000Z-' + ('a' * 40)
$pattern = '^\d{8}T\d{6}Z-[0-9a-f]{40}$'

function Invoke-BackupServer {
    param([string]$Action, [string]$Id, [string]$OutputPath)
    if ($Action -eq 'list') {
        return '["20261130T210000Z-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","20261130T210001Z-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"]'
    }
    if ($Action -ne 'export') { throw 'Unexpected test operation.' }
    Copy-Item -LiteralPath $script:fixturePackage -Destination $OutputPath
}

try {
    New-Item -ItemType Directory -Path $destination, $fixture | Out-Null
    $list = @(Get-BackupList)
    if ($list.Count -ne 2 -or $list[0] -ne $id) { throw 'Backup list parsing failed.' }
    $files = Join-Path $testRoot 'files'
    New-Item -ItemType Directory -Path (Join-Path $files 'socios\1') -Force | Out-Null
    Set-Content -LiteralPath (Join-Path $files 'socios\1\archivo.pdf') -Value 'legajo'
    & $tar -czf (Join-Path $fixture 'legajos.tar.gz') -C $files .
    if ($LASTEXITCODE -ne 0) { throw 'Fixture archive failed.' }
    Set-Content -LiteralPath (Join-Path $fixture 'database.sql.gz') -Value 'database'
    Set-Content -LiteralPath (Join-Path $fixture 'metadata.json') -Value '{}'
    '{"socios":{"1":"Ana Perez","2":"Ana Perez"},"clientes":{"3":"Nombre: Cliente"}}' |
        Set-Content -LiteralPath (Join-Path $fixture 'legajos-index.json') -Encoding UTF8
    $hashes = @{}
    foreach ($name in @('database.sql.gz', 'legajos.tar.gz', 'metadata.json', 'legajos-index.json')) {
        $hashes[$name] = (Get-FileHash -LiteralPath (Join-Path $fixture $name) -Algorithm SHA256).Hash.ToLowerInvariant()
    }
    $hashes | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $fixture 'checksums.json') -Encoding UTF8
    & $tar -cf $script:fixturePackage -C $fixture database.sql.gz legajos.tar.gz metadata.json legajos-index.json checksums.json
    if ($LASTEXITCODE -ne 0) { throw 'Fixture package failed.' }
    Sync-One -Id $id
    $base = Join-Path $destination "respaldo-$id"
    $legajos = Join-Path $base 'legajos_20261130T210000Z'
    foreach ($path in @('socios\Ana Perez - ID 1\archivo.pdf',
                        'socios\Ana Perez - ID 2',
                        'clientes\Nombre_ Cliente - ID 3')) {
        if (-not (Test-Path -LiteralPath (Join-Path $legajos $path))) { throw "Missing $path" }
    }
    if (-not (Test-Path -LiteralPath (Join-Path $base 'database.sql.gz'))) { throw 'Missing database backup.' }
    Sync-One -Id $id
    Set-Content -LiteralPath (Join-Path $fixture 'database.sql.gz') -Value 'corrupted'
    & $tar -cf $script:fixturePackage -C $fixture database.sql.gz legajos.tar.gz metadata.json legajos-index.json checksums.json
    if ($LASTEXITCODE -ne 0) { throw 'Corrupt fixture package failed.' }
    $badId = '20261130T210001Z-' + ('b' * 40)
    $failed = $false
    try { Sync-One -Id $badId } catch { $failed = $true }
    if (-not $failed -or (Test-Path -LiteralPath (Join-Path $destination "respaldo-$badId"))) {
        throw 'Corrupt backup was accepted.'
    }
    if (@(Get-ChildItem -LiteralPath $destination -Force | Where-Object { $_.Name -like '.transfer-*' }).Count -ne 0) {
        throw 'Incomplete transfer was not cleaned up.'
    }
    Write-Output 'Windows backup transfer tests passed.'
} finally {
    if (Test-Path -LiteralPath $testRoot) { Remove-Item -LiteralPath $testRoot -Recurse -Force }
}
