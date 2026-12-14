$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (-not (Test-Path ".\data\nihongo_hub.db")) {
    Write-Host "[Nihongo Hub] 首次启动，正在导入 N5-N1 基座与个人数据..." -ForegroundColor Cyan
    python -m app.seed.importer
}

Write-Host "[Nihongo Hub] 启动服务: http://localhost:8765" -ForegroundColor Green
Write-Host "[Nihongo Hub] MCP Streamable HTTP 端点: http://localhost:8765/mcp" -ForegroundColor Green
Write-Host "[Nihongo Hub] OpenAPI 文档: http://localhost:8765/docs" -ForegroundColor Green
python -m uvicorn app.main:app --host 0.0.0.0 --port 8765
