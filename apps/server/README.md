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

### 真实模型验收

`app/tests/test_llm_real.py` 的 6 组测试会调用当前配置的真实模型并消耗额度。默认测试仍会排除这些用例。需要测真实模型时，先按上面的隔离步骤创建 `$testServer` 和 `$python`，再从仓库根目录执行以下命令。测试通过路径读取原配置，密钥不写入隔离目录。传给模型的内容来自合成账户。后台定时器暂停，由用例按设置时间直接触发调度任务。

```powershell
$previous = $env:LIFEOS_TEST_LLM_CONFIG
$env:LIFEOS_TEST_LLM_CONFIG = (Resolve-Path -LiteralPath 'config/llm_config.json').Path
Push-Location $testServer
try {
    & $python -m pytest -q -s -m llm_real --tb=line --show-capture=no app/tests/test_llm_real.py
    if ($LASTEXITCODE -ne 0) { throw "真实模型测试退出码 $LASTEXITCODE" }
} finally {
    Pop-Location
    $env:LIFEOS_TEST_LLM_CONFIG = $previous
}
```

检查输出中 6 组均为通过。没有配置密钥时会跳过，不能计为通过。每次完整运行通常需要 10 次真实生成，接口重试可能增加调用次数。连接测试会检查首次生成与第二次缓存命中，其他流程会校验生成来源和结果结构。模型每次输出可能不同，建议另行抽查事实和建议是否符合输入。

### 模型输出一致性

[提示词](app/services/prompts.py)统一约定资料范围、原词复用、同分排序和输出格式。行动优先沿用原文动作和明确时长，无明确时长时按首个动词估时。小结依次写完成项、可核对的记录和至多一个下一步。推演中的雷达分数属于情景假设，缺少自评时用 5 标记基线，已有自评且与关键变量直接对应的维度假设增加 1 分，最高 10 分。未提供的趋势保留为“未提供”。

[模型适配器](app/services/llm.py)请求 `temperature=0`，保留用户设置的思考强度。若兼容端点返回提及该参数的 400 或 422，则去掉此参数再试。账号、模型、提示词、输入或温度变化时分别缓存。结构不合规的计划不会写入缓存，格式错误只附加最近一次校验提示，网络重试不追加异常信息。

比较提示词时，在隔离测试里对同一份合成资料重复调用生成函数。可传入 `types.SimpleNamespace(info={})` 作为 `db`，让适配器跳过账户缓存。记录调用次数、是否降级、行动顺序与分钟数、关键变量和正文差异。低温度有助于降低变化，不能保证每次生成逐字相同。正常使用时仍按账户复用缓存，已有小结和报告不因提示词更新而自动重写。

### 浏览器验收

已安装 Chrome 且后端虚拟环境可用时，可以从仓库根目录执行自动验收。首次运行需安装 Python 版 Playwright。脚本使用独立的 Chrome 会话、随机回环端口和 `.tmp-run` 下的临时目录，退出时自动清理。运行前请移除当前终端中的 `LIFEOS_*` 环境变量。

```powershell
$python = Join-Path (Get-Location) 'apps\server\.venv\Scripts\python.exe'
uv pip install --python $python playwright
npm --prefix apps/web run build
if ($LASTEXITCODE -ne 0) { throw '前端构建失败' }
& $python apps/server/scripts/browser_e2e.py
```

脚本验证目标到今日待办、看板和时间轴、私密记录编辑、手机宽度下的统计图、知识库、MCP 令牌与审计、跨账户备份恢复、缓存与重新登录。未来推演使用本地模板，额外注入一组雷达图数据验证渲染。脚本还会模拟一次账户接口暂时不可用，验证重试。

手动验收可按以下步骤准备隔离环境。

1. 另建 `.tmp-run\ui-<运行编号>`，沿用 `apps/server` 和 `apps/web/dist` 的布局，放入当前后端源码与前端构建产物。沿用上面的环境变量检查，使用隔离目录生成的数据和密钥。
2. 在隔离根目录的 `config/server.json` 设置 `host` 为 `127.0.0.1`、`port` 为一个空闲端口，例如 `18766`。从隔离的 `apps/server` 目录执行 `python -m app.main`，可使用仓库虚拟环境中 Python 的绝对路径。正式库 `data/lifeos.db`、正式附件和真实模型配置均留在原位置。
3. 注册测试账号前，确认浏览器访问的是测试端口、`/api/health` 正常，并检查隔离根目录下生成了 `data/lifeos.db`。浏览器自动化使用独立会话，生成的截图和备份样本存入本轮隔离目录。

### 记录与清理

记录本轮的测试目录、测试端口、通过或跳过的用例及验收限制。完成后先停止本轮启动的服务、关闭测试浏览器会话，再核对测试目录的绝对路径。验收材料需要保留时，将其留在本轮目录并记录保留范围。无需保留时，仅清理该轮专用目录及本轮创建的其他临时路径，范围包括测试库、SQLite 的 WAL/SHM 文件、附件、备份样本和浏览器测试资料。项目根目录的 `data/`、`config/` 以及其他轮次的资料应排除在清理范围外。

## v2.1 专项回归

按上面的隔离策略运行全量 pytest 和浏览器验收。构建前端且 Chrome 与 Playwright 可用时，在仓库根目录额外运行下列命令。验收只使用临时数据，模型通过回环地址模拟，本地备份测试拦截外部连接。

```powershell
$python = Join-Path (Get-Location) 'apps/server/.venv/Scripts/python.exe'
npm.cmd --prefix apps/web test
& $python apps/server/scripts/capability_audit.py --strict
& $python apps/server/scripts/capability_audit.py --browser --strict
& $python apps/server/scripts/restart_smoke.py
& $python apps/server/scripts/upgrade_smoke.py
```

严格模式有不达标项时退出码为 1。性能数字是同机样本，未作为硬性门槛。服务启动时使用内联迁移，新建 goal_snapshots，并为目标、记录、日小结和周期报告补齐字段。版本 2 的账户备份包含快照、奖励、兑换和自定义成就。版本 1 的包按原内容恢复并在预览中列出缺失表。

升级测试要求本地 Git 历史包含 v1.5 提交 `f476397`、v1.6 提交 `303204a`、v1.7 提交 `cf300d7`、v1.8 提交 `d177bc6`、v1.9 提交 `2153b7a` 和 v2.0 提交 `2673c8c`。脚本在临时目录还原旧版源码并创建样本，验证原库升级和旧包导入。v1.6 为账户增加每日预算，为目标快照增加采纳时的进度数据，为本机备份增加演练状态与校验值。备份格式仍为 v2，缺少这些字段的旧包可继续恢复。

v1.7 移除备份上传。升级脚本只在隔离的历史版本使用旧接口创建样本，随后检查原地迁移和导入结果。当前版本的备份设置只接受布尔字段 `auto_enabled`。每周草案、预算建议和停滞检测均使用本机数据。

v1.8 为 actions 表增加首次计划日期、首次预计分钟数和实际分钟数。旧库和旧包会保留空值。专项验收覆盖首次计划保留、跨账户拒绝、重启与恢复后用时一致、实际用时预算推荐、目标快照和习惯去重。能力检查对 100 条和 1 万条待办分别测量近 90 天执行分析的接口耗时。

v1.9 复用原有待办、目标快照与本机备份表。新增 `app/tests/test_adaptive.py` 覆盖估时与预算、星期分配、持续投入提醒、复盘效果分组与个人恢复包。浏览器测试只在本轮临时库中构造 4 周的历史样本。升级脚本分别验证 v1.5 至 v1.8 的原地升级和备份导入，并为每个样本执行个人恢复检查。

v2.0 新增 `app/tests/test_workspace.py`，覆盖目标提醒只读、跨账户校验、私密记录隔离、资料分页与恢复、周计划改期和估时误差。启动时自动补齐 `entries` 和 `knowledge_notes` 的目标字段，以及 `actions` 的周次和估时来源。备份格式仍为 v2。升级脚本另用 v1.9 私密与普通记录混合的旧包检查导入。严格模式新增万条记录与万条待办的个人恢复演练，用数量和校验结果判定通过。

v2.1 新增 `app/tests/test_long_term.py` 与 `app/tests/test_restore_files.py`。覆盖跨年与闰日、目标快照可比性、预算余量、账户隔离、大附件分块处理、目标文件冲突、导入回滚及重试。`restart_smoke.py` 仅在隔离副本的子进程内中断恢复，重启后核对提交前后两种结果。升级脚本新增 v2.0 资料关联的原地升级与旧包导入。重启或测试前请确保没有其他服务进程共用同一数据目录。
