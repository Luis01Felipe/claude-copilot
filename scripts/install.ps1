<#
.SYNOPSIS
Instala o Piu (pacote piu) nesta pasta.

.DESCRIPTION
Cria o ambiente Python do projeto com o uv, instala as dependências nas versões do uv.lock,
baixa o modelo de voz, roda uma verificação rápida e cria os atalhos do aplicativo no menu
Iniciar e na área de trabalho. Se o Claude Code estiver instalado, registra nele o plugin do Piu:
as ferramentas e as skills, que também valem na aba Code do app do Claude.
Fora da pasta do projeto, só mudam os dois atalhos (-SemAtalhos para não criar) e o registro do
plugin (-SemPlugin para não registrar).

.EXAMPLE
powershell -ExecutionPolicy Bypass -File scripts\install.ps1

.EXAMPLE
powershell -ExecutionPolicy Bypass -File scripts\install.ps1 -SemVoz
#>
param(
    [switch]$SemVoz,     # não baixa o modelo de voz agora (ele é baixado no primeiro uso do microfone)
    [switch]$SemTestes,  # não roda a verificação rápida no final
    [switch]$SemPlugin,  # não registra o plugin (ferramentas e skills) no Claude Code
    [switch]$SemAtalhos  # não cria os atalhos no menu Iniciar e na área de trabalho
)

$ErrorActionPreference = "Stop"
$raiz = Split-Path -Parent $PSScriptRoot
Set-Location $raiz

function Passo($texto) {
    Write-Host ""
    Write-Host "== $texto" -ForegroundColor Cyan
}

if ($env:OS -ne "Windows_NT") {
    Write-Host "Este projeto só funciona no Windows 10 ou 11." -ForegroundColor Red
    exit 1
}

Passo "Conferindo o uv"
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "O uv não está instalado. Instale e rode este script de novo:" -ForegroundColor Yellow
    Write-Host "  winget install --id=astral-sh.uv -e"
    Write-Host "  Outras formas: https://docs.astral.sh/uv/getting-started/installation/"
    exit 1
}
uv --version

Passo "Instalando o Python 3.12 e as dependências (alguns minutos na primeira vez)"
uv sync --locked
if ($LASTEXITCODE -ne 0) {
    Write-Host "A instalação das dependências falhou. Veja a mensagem acima." -ForegroundColor Red
    exit 1
}
$python = Join-Path $raiz ".venv\Scripts\python.exe"

if (-not $SemVoz) {
    Passo "Modelo de voz (Whisper small, cerca de 480 MB)"
    if (Test-Path (Join-Path $raiz "models\whisper-small\model.bin")) {
        Write-Host "Já está em models\whisper-small."
    } else {
        & $python -c "from faster_whisper import download_model; download_model('small', output_dir=r'models\whisper-small')"
        if ($LASTEXITCODE -ne 0) {
            Write-Host "Não consegui baixar agora. O mascote tenta de novo no primeiro uso do microfone." -ForegroundColor Yellow
        } else {
            Write-Host "Modelo gravado em models\whisper-small."
        }
    }
}

if (-not $SemTestes) {
    Passo "Verificação rápida"
    $env:PYTHONUTF8 = "1"
    $falhou = $false
    foreach ($teste in @("tests\test_units.py", "tests\test_logic.py")) {
        cmd /c "`"$python`" $teste >nul 2>&1"
        if ($LASTEXITCODE -ne 0) {
            $falhou = $true
            Write-Host "FALHA  $teste" -ForegroundColor Red
        } else {
            Write-Host "ok     $teste"
        }
    }
    if ($falhou) {
        Write-Host "Rode o teste que falhou para ver o motivo: .venv\Scripts\python.exe <arquivo>" -ForegroundColor Yellow
        exit 1
    }
}

$abrir = "com dois cliques em mascote.cmd"
if (-not $SemAtalhos) {
    Passo "Atalhos do aplicativo"
    & $python -m piu.shortcuts install
    if ($LASTEXITCODE -eq 0) {
        $abrir = "pelo atalho Piu, no menu Iniciar ou na área de trabalho"
    } else {
        Write-Host "Não consegui criar os atalhos. O mascote abre normalmente por mascote.cmd." -ForegroundColor Yellow
    }
}

$plugin = $false
if (-not $SemPlugin) {
    Passo "Ferramentas e skills no Claude Code"
    & $python -m piu.plugin install
    $plugin = $LASTEXITCODE -eq 0
    if (-not $plugin) {
        Write-Host "O mascote funciona do mesmo jeito. Para registrar depois, rode nesta pasta:" -ForegroundColor Yellow
        Write-Host "  .venv\Scripts\python.exe -m piu.plugin install"
    }
}

Passo "Pronto"
$pythonJson = $python.Replace("\", "\\")
Write-Host "1. Abra o mascote $abrir."
Write-Host "   Para ele abrir junto com o Windows: Ajustes do mascote > Abrir com o Windows."
Write-Host ""
if ($plugin) {
    Write-Host "2. No Claude Code e na aba Code do app do Claude, as ferramentas e as skills já estão prontas:"
    Write-Host "   feche e abra o Claude. Para a aba Chat do app, adicione esta entrada em mcpServers"
} else {
    Write-Host "2. Para o app do Claude usar as ferramentas, adicione esta entrada em mcpServers"
}
Write-Host "   (Configurações > Desenvolvedor > Editar configuração) e reinicie o app:"
Write-Host ""
Write-Host "    `"piu`": {"
Write-Host "      `"command`": `"$pythonJson`","
Write-Host "      `"args`": [`"-m`", `"piu`"]"
Write-Host "    }"
Write-Host ""
Write-Host "Atualizações: o mascote confere as versões novas ao abrir e se atualiza sozinho"
Write-Host "(Ajustes > Atualizar sozinho). Sem o mascote, rode atualizar.cmd nesta pasta."
Write-Host ""
if (Test-Path (Join-Path $env:USERPROFILE ".claude\.credentials.json")) {
    Write-Host "3. Login do Claude Code encontrado: o chat do mascote já pode ser usado."
} else {
    Write-Host "3. Não encontrei o login do Claude Code. O chat do mascote precisa de uma IA:" -ForegroundColor Yellow
    Write-Host "   instale o Claude Code, rode 'claude' num terminal e entre na sua conta."
    Write-Host "   Ou use o Codex CLI (codex login), o Ollama ou o LM Studio: o mascote mostra as IAs que encontrar."
}
