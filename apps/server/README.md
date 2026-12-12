# LifeOS Server

```powershell
# 环境(工作区内)
$env:Path = "C:\Users\zdl20\.local\bin;$env:Path"
$env:UV_CACHE_DIR = "D:\ai\code\.uv-cache"
$env:UV_PYTHON_INSTALL_DIR = "D:\ai\code\.uv-python"

cd D:\ai\code\lifeos\apps\server
uv venv --python 3.12 .venv
.venv\Scripts\python -m uv pip install -e ".[dev]"

# 启动
.venv\Scripts\python -m uvicorn app.main:app --port 8000 --reload
```

## 隔离数据库测试策略

后端回归和浏览器验收分别使用新建的 SQLite 数据库。每轮通过注册接口创建测试账号，用合成记录、目标、笔记和附件验证业务。备份恢复至少使用一个源账户和一个空的恢复账户，以检查数据关系、附件和原 PIN 解锁。需要验证普通用户权限时，先注册管理员，再注册普通用户。

### 后端回归

在仓库根目录用 PowerShell 执行。命令复用已安装依赖的 Python 环境，在 `.tmp-run` 下创建本轮源码副本，应用由此解析独立的数据目录和配置目录。测试夹具可再为单个测试创建临时库。默认使用本地模板或模拟模型，pytest 会排除 `llm_real` 用例。

```powershell
$repo = (Get-Location).Path
$python = Join-Path $repo 'apps\server\.venv\Scripts\python.exe'
$testRoot = Join-Path $repo ('.tmp-run\pytest-' + [guid]::NewGuid().ToString('N'))
$testServer = Join-Path $testRoot 'apps\server'

if (Test-Path Env:LIFEOS_DATABASE_URL) { throw '请在未设置 LIFEOS_DATABASE_URL 的终端运行。' }
if (Test-Path Env:LIFEOS_FILES_DIR) { throw '请在未设置 LIFEOS_FILES_DIR 的终端运行。' }
if (Test-Path Env:LIFEOS_JWT_SECRET) { throw '请在未设置 LIFEOS_JWT_SECRET 的终端运行。' }

New-Item -ItemType Directory -Path $testServer -Force | Out-Null
Copy-Item -LiteralPath (Join-Path $repo 'apps\server\app') -Destination $testServer -Recurse
Copy-Item -LiteralPath (Join-Path $repo 'apps\server\pyproject.toml') -Destination $testServer
Write-Output "测试目录 $testRoot"

Push-Location $testServer
try {
    & $python -m pytest
    if ($LASTEXITCODE -ne 0) { throw "pytest 退出码 $LASTEXITCODE" }
} finally {
    Pop-Location
}
```

### 浏览器验收

1. 另建 `.tmp-run\ui-<运行编号>`，沿用 `apps/server` 和 `apps/web/dist` 的布局，放入当前后端源码与前端构建产物。沿用上面的环境变量检查，使用隔离目录生成的数据和密钥。
2. 在隔离根目录的 `config/server.json` 设置 `host` 为 `127.0.0.1`、`port` 为一个空闲端口，例如 `18766`。从隔离的 `apps/server` 目录执行 `python -m app.main`，可使用仓库虚拟环境中 Python 的绝对路径。正式库 `data/lifeos.db`、正式附件和真实模型配置均留在原位置。
3. 注册测试账号前，确认浏览器访问的是测试端口、`/api/health` 正常，并检查隔离根目录下生成了 `data/lifeos.db`。浏览器自动化使用独立会话，生成的截图和备份样本存入本轮隔离目录。

### 记录与清理

记录本轮的测试目录、测试端口、通过或跳过的用例及验收限制。完成后先停止本轮启动的服务、关闭测试浏览器会话，再核对测试目录的绝对路径。验收材料需要保留时，将其留在本轮目录并记录保留范围。无需保留时，仅清理该轮专用目录及本轮创建的其他临时路径，范围包括测试库、SQLite 的 WAL/SHM 文件、附件、备份样本和浏览器测试资料。项目根目录的 `data/`、`config/` 以及其他轮次的资料应排除在清理范围外。
