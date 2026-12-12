<#
.SYNOPSIS
    Sincroniza e envia (git add, commit e push) novos scripts ou alterações para o GitHub.
#>

param(
    [string]$Mensagem = ""
)

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

Write-Host "==> Verificando alterações no repositório..." -ForegroundColor Cyan
git status -s

$changes = git status --porcelain
if (-not $changes) {
    Write-Host "  [OK] Nenhuma alteração pendente para enviar." -ForegroundColor Green
    exit 0
}

if (-not $Mensagem) {
    $Mensagem = Read-Host "Digite uma mensagem para o commit (ENTER para padrão)"
    if (-not $Mensagem) {
        $Mensagem = "Atualiza scripts Tapir ($(Get-Date -Format 'yyyy-MM-dd HH:mm'))"
    }
}

git add .
git commit -m $Mensagem
git push

Write-Host "`n  [OK] Scripts enviados para o GitHub com sucesso!" -ForegroundColor Green
