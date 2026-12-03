$ErrorActionPreference = "Stop"
Set-Location "$PSScriptRoot\frontend"; npm run build;                          if ($LASTEXITCODE) { throw "UI build failed" }
Set-Location "$PSScriptRoot\backend";  pyinstaller backend.spec --noconfirm;   if ($LASTEXITCODE) { throw "Backend build failed" }
Set-Location "$PSScriptRoot\electron"; npm run dist;                            if ($LASTEXITCODE) { throw "Installer build failed" }
Set-Location $PSScriptRoot