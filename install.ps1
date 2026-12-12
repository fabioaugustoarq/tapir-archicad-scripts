<#
.SYNOPSIS
    Instalador automático completo do Tapir para Archicad + Scripts Customizados + MCP.
.DESCRIPTION
    Pode ser executado com 1 único comando via:
    irm https://raw.githubusercontent.com/fabioaugustoarq/tapir-archicad-scripts/main/install.ps1 | iex
#>

[CmdletBinding()]
param(
    [string]$RepoUrl = "https://github.com/fabioaugustoarq/tapir-archicad-scripts.git",
    [string]$InstallDir = ""
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

function Write-Step($msg) {
    Write-Host "`n==> $msg" -ForegroundColor Cyan
}

function Write-Ok($msg) {
    Write-Host "  [OK] $msg" -ForegroundColor Green
}

function Write-Warn($msg) {
    Write-Host "  [AVISO] $msg" -ForegroundColor Yellow
}

function Refresh-Path {
    $machinePath = [System.Environment]::GetEnvironmentVariable("Path", "Machine")
    $userPath    = [System.Environment]::GetEnvironmentVariable("Path", "User")
    $env:Path    = "$userPath;$machinePath;$env:USERPROFILE\.local\bin"
}

function Find-UvxPath {
    $cmd = Get-Command uvx -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    $local = Join-Path $env:USERPROFILE ".local\bin\uvx.exe"
    if (Test-Path $local) { return $local }
    return "uvx"
}

Write-Host "============================================================" -ForegroundColor Magenta
Write-Host "   INSTALADOR AUTOMÁTICO TAPIR ARCHICAD + SCRIPTS + MCP     " -ForegroundColor Magenta
Write-Host "============================================================" -ForegroundColor Magenta

# ------------------------------------------------------------------
# 1. Verificar / Instalar Git e uv (e Python 3.12 via uv)
# ------------------------------------------------------------------
Write-Step "1. Verificando pré-requisitos (Git, uv, Python)..."
Refresh-Path

if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    Write-Warn "Git não encontrado. Instalando via winget..."
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        winget install --id Git.Git -e --source winget --accept-package-agreements --accept-source-agreements
        Refresh-Path
    } else {
        throw "winget não disponível. Instale o Git manualmente em https://git-scm.com/download/win e execute novamente."
    }
}
Write-Ok "Git disponível: $(git --version)"

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Warn "uv não encontrado. Instalando uv..."
    Invoke-RestMethod https://astral.sh/uv/install.ps1 | Invoke-Expression
    Refresh-Path
}
Write-Ok "uv disponível: $(uv --version)"

$pyCheck = & uv python find 3.12 2>$null
if (-not $pyCheck) {
    Write-Warn "Python 3.12 não encontrado pelo uv. Instalando Python 3.12..."
    & uv python install 3.12
}
Write-Ok "Python 3.12 pronto."

# ------------------------------------------------------------------
# 2. Clonar ou atualizar o repositório
# ------------------------------------------------------------------
Write-Step "2. Preparando repositório de scripts..."

$isLocalRepo = $false
if ($PSScriptRoot -and (Test-Path (Join-Path $PSScriptRoot "pyproject.toml"))) {
    $TargetDir = $PSScriptRoot
    $isLocalRepo = $true
} elseif ($InstallDir) {
    $TargetDir = $InstallDir
} else {
    $defaultDir = Join-Path $env:USERPROFILE "Tapir-Archicad"
    if (Test-Path "D:\ARCHICAD\TAPIR\.git") {
        $TargetDir = "D:\ARCHICAD\TAPIR"
    } else {
        $TargetDir = $defaultDir
    }
}

if (Test-Path (Join-Path $TargetDir ".git")) {
    Write-Ok "Repositório encontrado em $TargetDir. Atualizando (git pull)..."
    git -C $TargetDir pull --ff-only
} elseif (-not $isLocalRepo) {
    if ($RepoUrl -like "*SEU_USUARIO*") {
        throw "URL do repositório não configurada. Informe -RepoUrl 'https://github.com/usuario/repo.git'."
    }
    Write-Host "  Clonando $RepoUrl -> $TargetDir..."
    git clone $RepoUrl $TargetDir
}
Write-Ok "Repositório pronto em: $TargetDir"

# ------------------------------------------------------------------
# 3. Criar .venv e instalar dependências Python
# ------------------------------------------------------------------
Write-Step "3. Instalando dependências Python com uv..."
Push-Location $TargetDir
try {
    & uv sync
    Write-Ok "Ambiente virtual (.venv) e pacotes Python configurados."
} finally {
    Pop-Location
}

# ------------------------------------------------------------------
# 4. Baixar e instalar o Tapir Add-On no Archicad
# ------------------------------------------------------------------
Write-Step "4. Instalando Tapir Add-On para Archicad..."
$installAddon = Read-Host "Deseja baixar e instalar a última versão do Tapir Add-On para Archicad? (S/n)"
if ($installAddon -eq "" -or $installAddon -match "^[SsYy]") {
    $acProc = Get-Process -Name "Archicad" -ErrorAction SilentlyContinue
    if ($acProc) {
        Write-Warn "O Archicad está aberto! Feche o Archicad antes de instalar o Add-On."
        Read-Host "Feche o Archicad e pressione ENTER para continuar"
    }

    try {
        $release = Invoke-RestMethod -Uri "https://api.github.com/repos/ENZYME-APD/tapir-archicad-automation/releases/latest" -Headers @{ "User-Agent" = "TapirInstallerScript" }
        $asset = $release.assets | Where-Object { $_.name -like "*TapirInstaller_Win*.exe" } | Select-Object -First 1
        if (-not $asset) {
            $asset = $release.assets | Where-Object { $_.name -like "*.exe" } | Select-Object -First 1
        }

        if ($asset) {
            $installerPath = Join-Path $env:TEMP $asset.name
            Write-Host "  Baixando $($asset.name) ($($release.tag_name))..."
            Invoke-WebRequest -Uri $asset.browser_download_url -OutFile $installerPath
            Write-Host "  Executando instalador do Tapir Add-On..."
            Start-Process -FilePath $installerPath -Wait
            Write-Ok "Instalador do Tapir Add-On concluído."
        } else {
            Write-Warn "Instalador .exe não encontrado na release $($release.tag_name). Baixe manualmente em: $($release.html_url)"
        }
    } catch {
        Write-Warn "Falha ao baixar Tapir Add-On automaticamente: $_"
        Write-Warn "Você pode baixar manualmente em: https://github.com/ENZYME-APD/tapir-archicad-automation/releases"
    }
} else {
    Write-Warn "Instalação do Tapir Add-On pulada."
}

# ------------------------------------------------------------------
# 5. Vincular custom-scripts em Documentos\Tapir
# ------------------------------------------------------------------
Write-Step "5. Configurando scripts customizados em Documentos\Tapir..."
$docsDir = [Environment]::GetFolderPath("MyDocuments")
$docsTapir = Join-Path $docsDir "Tapir"
$docsCustom = Join-Path $docsTapir "custom-scripts"
$repoCustom = Join-Path $TargetDir "custom-scripts"

if (-not (Test-Path $docsTapir)) {
    New-Item -ItemType Directory -Force -Path $docsTapir | Out-Null
}

# Garantir config.json padrão se não existir
$configJson = Join-Path $docsTapir "config.json"
if (-not (Test-Path $configJson)) {
    @'
{
    "repositories": [
        {
            "displayName": "Tapir",
            "repoOwner": "ENZYME-APD",
            "repoName": "tapir-archicad-automation",
            "relativeLoc": "builtin-scripts",
            "token": "",
            "excludeFromDownloadPattern": "",
            "includePattern": "",
            "excludePattern": "",
            "uvProject": ""
        }
    ],
    "localFolders": [],
    "askUpdatingAddOnBeforeEachExecution": false,
    "uvLocation": "",
    "pythonLocation": ""
}
'@ | Set-Content -Path $configJson -Encoding UTF8
    Write-Ok "config.json padrão criado em $docsTapir"
}

if (Test-Path $docsCustom) {
    $item = Get-Item $docsCustom -Force
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
        Write-Ok "Junction já configurada em $docsCustom."
    } else {
        $backup = "${docsCustom}_backup_$(Get-Date -Format 'yyyyMMdd_HHmmss')"
        Write-Warn "Pasta existente encontrada em $docsCustom. Copiando scripts novos e criando backup em $backup..."
        Copy-Item -Path "$docsCustom\*" -Destination $repoCustom -Recurse -Force -ErrorAction SilentlyContinue
        Move-Item -Path $docsCustom -Destination $backup
        cmd /c mklink /J "`"$docsCustom`"" "`"$repoCustom`"" | Out-Null
        Write-Ok "Junction criada: $docsCustom -> $repoCustom (qualquer script criado lá já fica no Git!)"
    }
} else {
    cmd /c mklink /J "`"$docsCustom`"" "`"$repoCustom`"" | Out-Null
    Write-Ok "Junction criada: $docsCustom -> $repoCustom (qualquer script criado lá já fica no Git!)"
}

# ------------------------------------------------------------------
# 6. LibreDWG (opcional para baixar_dwgs.py)
# ------------------------------------------------------------------
$dwgExe = Join-Path $TargetDir "tools\libredwg\dwg2dxf.exe"
if (-not (Test-Path $dwgExe)) {
    Write-Step "6. Verificando LibreDWG (conversão DWG -> DXF)..."
    $dlDwg = Read-Host "Deseja baixar o LibreDWG (dwg2dxf.exe) para o script de rodapés? (S/n)"
    if ($dlDwg -eq "" -or $dlDwg -match "^[SsYy]") {
        try {
            $ldwgRel = Invoke-RestMethod -Uri "https://api.github.com/repos/LibreDWG/libredwg/releases/latest" -Headers @{ "User-Agent" = "TapirInstallerScript" }
            $zipAsset = $ldwgRel.assets | Where-Object { $_.name -like "*win64*.zip" -or $_.name -like "*w64*.zip" } | Select-Object -First 1
            if ($zipAsset) {
                $zipPath = Join-Path $env:TEMP $zipAsset.name
                Write-Host "  Baixando $($zipAsset.name)..."
                Invoke-WebRequest -Uri $zipAsset.browser_download_url -OutFile $zipPath
                $destLibre = Join-Path $TargetDir "tools\libredwg"
                New-Item -ItemType Directory -Force -Path $destLibre | Out-Null
                Expand-Archive -Path $zipPath -DestinationPath $destLibre -Force
                # Se extraiu dentro de subpasta, move para tools\libredwg
                $foundExe = Get-ChildItem $destLibre -Recurse -Filter "dwg2dxf.exe" | Select-Object -First 1
                if ($foundExe -and $foundExe.DirectoryName -ne $destLibre) {
                    Copy-Item "$($foundExe.DirectoryName)\*" $destLibre -Recurse -Force
                }
                Write-Ok "LibreDWG instalado em $destLibre"
            } else {
                Write-Warn "Pacote Windows do LibreDWG não encontrado automaticamente."
            }
        } catch {
            Write-Warn "Não foi possível baixar o LibreDWG agora: $_"
        }
    }
}

# ------------------------------------------------------------------
# 7. Configurar MCP (tapir-archicad-mcp) em Agente de IA
# ------------------------------------------------------------------
Write-Step "7. Configuração do MCP (tapir-archicad-mcp) para Agentes de IA"
$setupMcp = Read-Host "Deseja configurar o MCP do Archicad Tapir em algum Agente de IA? (S/N)"
if ($setupMcp -match "^[SsYy]") {
    $uvxPath = Find-UvxPath
    Write-Host "  Pré-carregando tapir-archicad-mcp via uvx..."
    try {
        & $uvxPath --native-tls --from tapir-archicad-mcp archicad-server --help | Out-Null
        Write-Ok "tapir-archicad-mcp baixado e pronto."
    } catch {
        Write-Warn "Não foi possível pré-carregar via uvx agora (será baixado na primeira execução)."
    }

    Write-Host "`n  Escolha o Agente de IA para configurar:"
    Write-Host "    [1] Antigravity ($env:USERPROFILE\.gemini\config\mcp_config.json)"
    Write-Host "    [2] Claude Desktop ($env:APPDATA\Claude\claude_desktop_config.json)"
    Write-Host "    [3] Cursor ($env:USERPROFILE\.cursor\mcp.json)"
    Write-Host "    [4] Outro caminho personalizado"
    $choice = Read-Host "  Digite o número (ou vários separados por vírgula, ex: 1,2)"

    $targets = @()
    foreach ($c in ($choice -split ",")) {
        switch ($c.Trim()) {
            "1" { $targets += (Join-Path $env:USERPROFILE ".gemini\config\mcp_config.json") }
            "2" { $targets += (Join-Path $env:APPDATA "Claude\claude_desktop_config.json") }
            "3" { $targets += (Join-Path $env:USERPROFILE ".cursor\mcp.json") }
            "4" {
                $customPath = Read-Host "  Informe o caminho completo do arquivo JSON de configuração MCP"
                if ($customPath) { $targets += $customPath }
            }
        }
    }

    foreach ($cfgPath in $targets) {
        $parent = Split-Path $cfgPath -Parent
        if (-not (Test-Path $parent)) {
            New-Item -ItemType Directory -Force -Path $parent | Out-Null
        }

        if (Test-Path $cfgPath) {
            try {
                $jsonObj = Get-Content $cfgPath -Raw -Encoding UTF8 | ConvertFrom-Json
            } catch {
                $jsonObj = [PSCustomObject]@{}
            }
        } else {
            $jsonObj = [PSCustomObject]@{}
        }

        if (-not ($jsonObj.PSObject.Properties.Name -contains "mcpServers")) {
            $jsonObj | Add-Member -MemberType NoteProperty -Name "mcpServers" -Value ([PSCustomObject]@{})
        }

        $tapirEntry = [PSCustomObject]@{
            command = $uvxPath
            args    = @("--from", "tapir-archicad-mcp", "archicad-server")
            env     = [PSCustomObject]@{
                UV_NATIVE_TLS = "true"
            }
        }

        if ($jsonObj.mcpServers.PSObject.Properties.Name -contains "ArchicadTapir") {
            $jsonObj.mcpServers.ArchicadTapir = $tapirEntry
        } else {
            $jsonObj.mcpServers | Add-Member -MemberType NoteProperty -Name "ArchicadTapir" -Value $tapirEntry
        }

        $jsonObj | ConvertTo-Json -Depth 10 | Set-Content -Path $cfgPath -Encoding UTF8
        Write-Ok "MCP ArchicadTapir configurado em: $cfgPath"
    }
    Write-Host "`n  Dica: Reinicie o seu Agente de IA e abra o Archicad com o Tapir ativo para testar!" -ForegroundColor Yellow
}

Write-Host "`n============================================================" -ForegroundColor Green
Write-Host "   INSTALAÇÃO CONCLUÍDA COM SUCESSO!                        " -ForegroundColor Green
Write-Host "============================================================" -ForegroundColor Green
Write-Host "  Pasta do repositório : $TargetDir"
Write-Host "  Scripts no Archicad  : $docsCustom"
Write-Host "  Para enviar novos scripts ao GitHub, rode: .\sync-and-push.ps1"
