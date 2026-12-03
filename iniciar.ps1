# Arranque rápido del RAG constitucional
# Ejecutar desde PowerShell en la raíz del repo: .\iniciar.ps1

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

# 1. Entorno virtual
if (-not (Test-Path ".venv")) {
    Write-Host "Creando entorno virtual .venv ..."
    python -m venv .venv
}

# 2. Dependencias
Write-Host "Instalando dependencias (requirements.txt) ..."
.venv\Scripts\Activate.ps1 | Out-Null
pip install -r requirements.txt | Out-Null

# 3. Servidor
Write-Host "Iniciando uvicorn en http://127.0.0.1:8000 ..."
Write-Host "Asegurate de tener Ollama activo: ollama serve"
python -m uvicorn backend.app:app --reload
