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

`app/tests/test_llm_real.py` 的 7 组测试会调用当前配置的真实模型并消耗额度。默认测试仍会排除这些用例。需要测真实模型时，先按上面的隔离步骤创建 `$testServer` 和 `$python`，再从仓库根目录执行以下命令。测试通过路径读取原配置，密钥不写入隔离目录。传给模型的内容来自合成账户。后台定时器暂停，由用例按设置时间直接触发调度任务。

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

检查输出中 7 组均为通过。没有配置密钥时会跳过，不能计为通过。每次完整运行通常需要 11 次真实生成，接口重试可能增加调用次数。连接测试会检查首次生成与第二次缓存命中，其他流程会校验生成来源和结果结构。模型每次输出可能不同，建议另行抽查事实和建议是否符合输入。

### 模型输出一致性

[提示词](app/services/prompts.py)统一约定资料范围、原词复用、同分排序和输出格式。行动优先沿用原文动作和明确时长，无明确时长时按首个动词估时。小结依次写完成项、可核对的记录和至多一个下一步。推演中的雷达分数属于情景假设，缺少自评时用 5 标记基线，已有自评且与关键变量直接对应的维度假设增加 1 分，最高 10 分。未提供的趋势保留为“未提供”。

[模型适配器](app/services/llm.py)请求 `temperature=0`，保留用户设置的思考强度。若兼容端点返回提及该参数的 400 或 422，则去掉此参数再试。账号、模型、提示词、输入或温度变化时分别缓存。读取缓存时复核时间和结构。模型生成日志只记功能、耗时和结果类别，适配器不把提供方报错正文附回提示词。结构不合规的计划不会写入缓存，格式错误只附加最近一次校验提示，网络重试不追加异常信息。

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

### 目标拆解到复盘的浏览器验证

在上面的隔离环境中构建前端后，从仓库根目录运行。脚本启动临时服务和独立 Chrome 会话，在 Python 临时目录创建数据库。可以事先将当前进程的 `TEMP` 和 `TMP` 设为 Python 可写的 D 盘目录。

```powershell
& $python apps/server/scripts/browser_ai_e2e.py
```

默认使用本地模板。脚本创建两条合成记录，分别授权和拒绝 AI 使用。模拟年度子目标已提交但浏览器收到 503，重试并核对任务数，随后依次生成月度规划、周任务和今日待办。重复点击后核对新增数量和提示，再完成一项、补录实际用时、生成小结、采纳复盘建议、刷新验证。新增后端测试位于 [test_generated_plan.py](app/tests/test_generated_plan.py)。

需要真实模型时显式运行 `& $python apps/server/scripts/browser_ai_e2e.py --live`。此操作消耗模型额度，通常发起 6 次生成，重试可能增加次数。仅模型适配器从现有配置读取密钥，测试使用合成输入。生成前检查拒绝授权的样本，真实模式下本地回退或缓存标记不符均判失败。未传参数时不读取正式模型配置。

`POST /api/llm/generate-tasks` 和 `POST /api/llm/generate-actions` 省略 `apply` 时仍只返回草稿。旧调用方可用 `apply=true` 批量写入。当前页面通过 `/api/plans/preview` 和 `/api/plans/confirm` 两步完成，按 `created` 和 `skipped` 显示结果。相同账户、目标、层级、父项下的同名任务去重，月度拆解按父任务和自然月判断。今日待办按账户、任务、日期和标题判断。已有内容不覆盖，普通手动添加不受影响。跨日、改名或重新生成语义相近但标题不同的项目不保证合并。

### 记录与清理

记录本轮的测试目录、测试端口、通过或跳过的用例及验收限制。完成后先停止本轮启动的服务、关闭测试浏览器会话，再核对测试目录的绝对路径。验收材料需要保留时，将其留在本轮目录并记录保留范围。无需保留时，仅清理该轮专用目录及本轮创建的其他临时路径，范围包括测试库、SQLite 的 WAL/SHM 文件、附件、备份样本和浏览器测试资料。项目根目录的 `data/`、`config/` 以及其他轮次的资料应排除在清理范围外。

## v2.12 接口与验收

### 月周重点与自动安排

| 接口 | 调用约定 |
|---|---|
| `GET /api/goals/workspace?priorities=true` | 复用工作台进度，额外返回本机日期 `date`、`priorities.month`（最多 3 项）、`priorities.week`（最多 2 项，含 `focus`）和已授权目标 `auto_plan_goal_ids`（含次日生效的授权）。只读，不调用模型或排程。 |
| `PUT /api/goals/priorities/month` | 传当月 1 日 `month`、`goal_id`、`previous_goal_id` 和所选目标的 `version`。首次选择时原目标为 `null`，取消时新目标为 `null` 并传原目标版本。换月失效，月份、原选择或版本变化返回 409。 |
| `PUT /api/today/focus` | 只保存周成果时传当天 `date`、`outcome`、`outcome_only=true`，可选 `goal_id`，修改已有成果时带上 `version`。不要同时传 `action_id`、`title` 或 `minutes`。不会新增今日待办。 |
| `PUT /api/goals/{goal_id}/auto-plan` | 传布尔值 `enabled` 和最新目标 `version`。返回 `enabled`、新版本和 `starts_on`。授权从次日生效，关闭立即生效。开关本身不写入或删除待办。 |
| `POST /api/projections/apply-suggestion` | `with_tasks` 默认 `false`，采纳只创建目标。委托一次拆解须明确传 `true`，不会授予长期自动安排权限。 |

**推荐口径**　按本机自然月和周一开始的自然周统计。完成数按实际完成日，用时按投入日，上期未完按最初安排日归属。优先复用 `pending_action_id` 指向的现有待办。下周草案 `GET /api/goals/next-week` 的 `preselected` 最多标记 2 个目标，跳过有未处理待办的目标。今日手动挑选和周任务拆成待办时，页面只预选第一条新待办，确认前可以改选。

**定时任务**　每天 02:00 按账户检查授权，服务启动时可补跑。只选已有的未完成周叶任务，每个账户每天最多新增 1 条。今日已有 3 条待做、预算不足时不新增。同目标今天已有安排、仍有待做、等待或待决定事项，或当周关联成果已交付时跳过该目标。暂停或完成目标即撤销授权，备份恢复后需重新授权。撤销授权保留已有待办。旧接口 `POST /api/today/auto-plan` 仍是一次手动请求。

**专项测试**　按[后端回归](#后端回归)准备隔离副本，在副本的 `apps/server` 下执行以下命令。浏览器用例从仓库根目录运行，见下方构建步骤。

```powershell
& $python -B -m pytest app/tests/test_priorities.py app/tests/test_priority_choices.py app/tests/test_goal_auto_plan.py app/tests/test_goal_priority_upgrade.py
```

### 目标复盘

前端和服务端一起升级，重启后刷新旧页面。下表中的请求均为 `POST`，路径前缀为 `/api/goals/{goal_id}/review`。本机日期以服务所在机器为准。

| 操作 | 请求与返回 |
|---|---|
| 打开复盘 | 请求体 `{"entries":[]}`。响应带 `Cache-Control: no-store`。可决策时 `choices` 含 `revision`、当日 `budget`、候选总数 `eligible` 和最多 5 条 `existing`。尚未设置预算时 `limit` 和 `remaining` 为 `null`。`used` 统计全账户今日待办与已完成项的估时，拆分安排按各自日期计入。 |
| 沿用已有待办 | `/link` 必传 `day`、`action_id` 与 `revision`。仅可关联候选中属于当前用户及目标、今天待完成且未被复盘关联的待办。优先顺延次数多的，再按编号升序。成功后返回 `decision` 与原 `action_id`。 |
| 新增或忽略 | `/decision` 传 `day`、`decision`、`task_id`、`source` 与 `revision`。新增时同时传 `title`、`minutes`。页面允许 1 至 240 分钟。兼容旧请求的 0 分钟和省略版本，默认 15 分钟。即使未传版本也检查目标和下一任务，新增时再核对剩余时间和同目标当日全部未完成待办的重名情况。 |
| 主动调整建议 | `?ai=true` 可传 `revision` 和至多 5 个 `{id,version}`。发送前检查候选记录版本与授权，新增的预算、候选清单和原文定位字段不进入模型输入。 |
| 再次打开 | `evidence.recorded_minutes` 是按记录日统计的近 7 天用时。`monitoring` 给出 `check_on` 和可跳转的 `today_id`。`follow_up` 在采纳日满 7 天后分别返回完成情况和进度变化。`baseline=after_add` 表示按新增步骤后的计划比较。 |

同日只能做一次决定。跨日、已处理、超预算或版本过期返回 409。若网络中断导致客户端无法确认结果，先重新读取，不自动重试新增。

复跑时从受信任的项目根目录执行下列 PowerShell 命令。浏览器用例需要本机 Chrome、Playwright 和已安装的项目依赖。脚本创建独立的临时账户和数据库。正在使用单端口服务时，在独立源码副本里构建，避免替换正在使用的静态资源。

```powershell
$python = (Resolve-Path .\apps\server\.venv\Scripts\python.exe).Path
npm.cmd --prefix apps/web test
npm.cmd --prefix apps/web run build
& $python -B apps/server/scripts/browser_priorities.py
& $python -B apps/server/scripts/browser_goal_review.py
& $python -B apps/server/scripts/review_performance.py --goals 1 --steps 20 --repeats 12
& $python -B apps/server/scripts/review_performance.py --goals 100 --steps 100 --repeats 12
```

性能脚本可用 `--project` 指定另一份已构建的本地项目。比较的是单目标复盘接口，包含本地 HTTP 与 JSON 解析。测试不调用模型。[详细样本与升级演练](../../test-reports/LifeOS-v2.12-端到端验收.md)

## v2.11 接口与验收

升级时同步更新浏览器资源和后端进程。没有新增表、索引、外部存储或后台任务。以下路径相对于 `/api`。

| 请求 | 约定 |
|---|---|
| `GET /timeline?view=year&date=2024-02-29&limit=50` | 首次读取返回概览、相邻周期和第一批记录。`view` 也支持 `day`、`week`、`month`。`limit` 为 1 到 100，省略时保留旧版整期读取。日期最晚为 9998 年末。 |
| 同一时间轴的其他窗口 | 跳首尾用 `edge=first` 或 `edge=last`。向后读传 `after_at`、`after_id`，向前读传 `before_at`、`before_id`。每次只选一组，均需 `limit`。使用返回游标 `next_cursor` 或 `previous_cursor` 的 `at`、`id` 原值，时间为本机时间，不附加时区。返回记录从早到晚排列，续页和首尾跳转省略全期信息。 |
| 从原文返回 | 用 `around_at` 和 `around_id` 读取目标附近的有序窗口及最新全期概览。客户端同时核对时间和编号，目标消失时提示用户。 |
| `GET /entries?entry_id=…&entry_at=…` 和 `POST /entries/unlock/{id}?entry_at=…` | 传入原始创建时间。原文不匹配时列表为空，解锁遇到替换时返回 412。PIN 只放在解锁请求体。 |
| `GET /timeline/reports/{type}/{key}/sample` | 只读且不缓存。`week` 示例 `2024-W09`，`month` 示例 `2024-02`，`year` 示例 `2024`。响应有 `total_entries`、`category_counts`、`samples` 和 `revision`。每条摘录为主分类与最多 60 个字符的短文本，总计最多 40 条。 |
| `POST /timeline/reports/local` | 请求体示例 `{"period_type":"year","period_key":"2024","compact":true}`。该端点始终在本机生成，不调用模型。旧进程没有这个端点时请求会失败，不会自动换到 AI 生成。 |
| `POST /timeline/reports/generate` | 同上，可将核对时的 `revision` 作为 `expected_sample` 提交。若发送材料变化，返回 412 并暂停调用，需重新核对。不给此字段时按当前授权生成。`compact=true` 只返回统计和生成结果，默认保留完整 `facts.entries` 和 `facts.sample`。生成已有报告会返回预览，仍需用原有的写入版本和票据确认采用。 |
| `GET /knowledge/notes` 和 `GET /knowledge/notes/{id}` | 笔记本分页可带 `folder_id` 和 `folder_created_at`。读取原文可带 `expected_updated_at`。目录或原文版本不符返回 412，刷新后再选。两项校验都保持旧调用方式可用。 |

**隔离复跑**　先在根目录构建前端。下列脚本用临时数据、随机回环端口和合成账户，不需要现有服务或模型。浏览器测试用 Google Chrome 和 Playwright。运行环境与上方的隔离数据库测试相同。

```powershell
$python = (Resolve-Path 'apps/server/.venv/Scripts/python.exe').Path
npm.cmd --prefix apps/web test
npm.cmd --prefix apps/web run build
& $python apps/server/scripts/browser_timeline.py
& $python apps/server/scripts/browser_collections.py
& $python apps/server/scripts/browser_reliability.py
& $python apps/server/scripts/capability_audit.py --strict
& $python apps/server/scripts/capability_audit.py --browser --strict
& $python apps/server/scripts/timeline_performance.py --rows 10000 --length 4096 --repeats 5 --trace
& $python apps/server/scripts/browser_latest.py --rows 10000 --repeats 3
& $python apps/server/scripts/browser_performance.py --rows 10000 --repeats 5 --first-only
& $python apps/server/scripts/browser_knowledge_performance.py --rows 10000 --length 4096 --repeats 5 --query-series
& $python apps/server/scripts/knowledge_performance.py --rows 10000 --length 4096 --repeats 5 --trace
```

对照 v2.10 时，在独立的旧版构建副本里使用相同的测量脚本，仅 `timeline_performance.py` 和 `browser_latest.py` 加 `--legacy`。从首批 50 条已可见开始，前者核对末尾 50 个编号，后者核对最后 50 条标题和末条是否进入视口。两版都在临时服务中禁用模型，比较的是本机摘要。`--trace` 将 Python 分配峰值与耗时分开测量，未包含 SQLite 的原生缓存。

**跨版验证**　`timeline_upgrade.py --previous <v2.10项目根目录>` 和 `knowledge_upgrade.py --previous <v2.9项目根目录>` 分别验证报告与笔记。传入受信任、已构建的旧版项目根目录。两个版本各自在独立进程中运行，仅传递本次合成数据、浏览器草稿及窗口标识，升级后重新登录。另见[验收数据与复跑边界](../../test-reports/LifeOS-v2.11-端到端验收.md)。

## v2.10 接口与验收

前后端一起升级后刷新页面。数据库表、索引与备份格式不变。本版对笔记本和领域的整组删除增加前置条件，旧页面和直接调用方需要升级。下表各路径均相对于 `/api/knowledge`。

| 请求 | 使用方法 |
|---|---|
| `GET /library` 和 `GET /folders` | 目录包含领域和笔记本的 `created_at`。归档只取 `/folders`，每行含 `id`、`name`、`created_at`、`domain`。旧的 `/tree` 仍可使用。 |
| `POST /search` | 正文中提交 `q`，可附 `folder_id` 和 `folder_created_at` 限定笔记本、`title_only` 只查标题。`limit` 默认和上限均为 40。把 `next_cursor` 中的三个字段合并到下页请求体。更改条件时丢弃游标。旧 `GET /search` 保持原形状。 |
| `POST /domains/{id}/delete-preview` 和 `POST /folders/{id}/delete-preview` | 首次提交 `{}`。可附 `note_ids`、`folder_ids` 两个编号数组，各不超过 512 个，获得范围内的 `affected_notes`、`affected_folders`。响应含 `revision`、数量和最多三篇最近笔记。 |
| 上述预览的分页请求 | 请求头 `X-LifeOS-Preview` 传回 `revision`。正文 `{"page":1}` 查看笔记，`{"page":1,"members":"folders"}` 查看领域下的笔记本及各自篇数。每页十项，返回 `members`、`page` 和 `pages`。同一版本覆盖所有页。 |
| `DELETE /domains/{id}` 和 `DELETE /folders/{id}` | 即使为空也要带 `X-LifeOS-Preview`。本账户未携带版本返回 428，删除范围变化返回 409，不属于当前账户或已不存在返回 404。重新预览并由用户再次确认。响应丢失时先检查当前目录，避免自动重发删除。 |
| 写入与移动 | 新建、修改和移动笔记，以及 `POST /api/inbox/confirm` 归档为笔记时可附 `expected_folder_created_at`。新建或移动笔记本、改名领域可附 `expected_domain_created_at`。移动笔记本也可附源笔记本创建时间及 `expected_source_id`。目标已替换时返回 412，保留输入并重新选择。 |

展开有待整理内容的收件箱时准备归档面板。删除清单在点击删除时加载。对同一浏览器、同账户中可读取的其他窗口笔记草稿，仅在核对时使用关联编号。发现新的关联时暂停删除。确认保留草稿并删除目录后，草稿仍在原浏览器内。不同浏览器、其他设备以及未能写入浏览器存储的输入无法参与此项检查。

在仓库根目录使用装有项目依赖和 Playwright 的 Python 运行。浏览器验收需先执行 `npm.cmd --prefix apps/web run build` 并安装本机 Chrome。所有命令使用临时账户、临时数据目录和随机本机端口。

```powershell
$python = Join-Path (Get-Location) 'apps\server\.venv\Scripts\python.exe'
& $python apps/server/scripts/browser_collections.py
& $python apps/server/scripts/browser_knowledge_performance.py --rows 400 --length 4096 --repeats 5
& $python apps/server/scripts/browser_knowledge_performance.py --rows 10000 --length 4096 --repeats 5
& $python apps/server/scripts/browser_knowledge_performance.py --rows 10000 --length 4096 --repeats 5 --query-series
& $python apps/server/scripts/knowledge_performance.py --rows 10000 --length 160 --repeats 5
& $python apps/server/scripts/knowledge_performance.py --rows 10000 --length 4096 --repeats 5 --trace
& $python apps/server/scripts/knowledge_performance.py --rows 400 --length 131072 --repeats 5 --trace
```

对照 v2.9 时将相同的 `knowledge_performance.py` 及 `browser_knowledge_performance.py` 放入对应版本的 `apps/server/scripts`，运行时附加 `--legacy`。浏览器脚本会分别记录暂存、打开整理面板、笔记本可选、知识库首屏和检索的时间。单个笔记本同时记录首批可读标题和完整 50 条的时点。新版同时记录当前笔记本内检索、在已有结果上勾选「仅搜标题」的耗时，并检查每步对应的接口请求次数。`--query-series` 在同一页分别测试一次输入整段词、连续逐字输入和逐字后按回车。各预热一次后从首个输入事件开始计时，分开记录请求前等待、HTTP 往返、页面更新和两次动画帧回调。`--trace` 在计时后单独跟踪 Python 分配的内存。每个请求的峰值涵盖同一进程内的客户端和服务端，不含 SQLite 原生缓冲区或浏览器。详见[验收记录](../../test-reports/LifeOS-v2.10-端到端验收.md)。

另可用 `knowledge_upgrade.py --previous` 指定一个可信的 v2.9 项目目录，前提是旧版和当前版都已构建前端。脚本分别启动两个版本的隔离服务，将旧版写入的合成数据库与草稿用于新版测试，检查目标关联、重复提交、旧删除调用和跨账户备份导入。不同端口之间仅传递合成草稿与窗口标识，登录凭据在各自实例中重新获取。旧版本源码与本机安装实例的用户数据均保持原样。

## v2.9 接口与验收

前后端一起升级后刷新页面。继续使用现有 SQLite、备份表和本机附件目录。下表记录 v2.9 的兼容行为。v2.10 起领域与笔记本的删除必须按上节先核对版本。

| 调用 | 约定 |
|---|---|
| `POST /api/knowledge/notes` | 可提交 32 位小写十六进制 `request_id`。同一账户、同一编号、相同标题、正文、笔记本与关联目标返回同一笔记。响应含 `id`、`title`、`created_at`、`updated_at`。原件变化或被删除时返回 409。省略编号仍可主动新建多份内容相同的笔记。 |
| `PUT /api/knowledge/notes/{id}` | 提交 `expected_updated_at`。若丢失保存回执，页面重新读取原笔记，确认同一原件且四个字段完全相同后才结束草稿。另存副本使用新的提交编号。 |
| `POST /api/entries` 和新建笔记冲突 | 同一账户下，可核对的普通记录或笔记分别在 409 响应中提供 `X-LifeOS-Entry-Id` 或 `X-LifeOS-Note-Id`，并附 `X-LifeOS-Created-At`。正文不在冲突响应中返回。私密记录没有这个核对入口。 |
| `DELETE /api/entries/{id}` 与 `DELETE /api/knowledge/notes/{id}` | 查询参数 `expected_updated_at` 携带列表中的版本。不同版本返回 409，页面保留输入并刷新列表。范围限单条删除，领域与笔记本的批量删除沿用原有确认流程。 |
| `POST /api/entries/{id}/attachments` | 表单提交 `upload_id` 和正文回执的 `expected_updated_at`。没有时间的旧草稿传 `match_submission=true` 要求上传编号匹配原新建编号。已确认的同一文件可以重放成功回执。其他文件在暂存前和落盘前复查目标，无法确认时返回 404 或 409 和 `X-LifeOS-Entry-State: stale`。删除过的普通记录再次用原编号提交时返回 409 和 `X-LifeOS-Entry-State: retired`。 |
| `POST /api/search/quick` | JSON 使用 `q`、`scope` 和可选 `after`。`all` 最多返回 8 条待办及目标、笔记、公开记录各 5 条。`todos`、`goals`、`notes`、`entries` 每页最多 12 条。省略 `scope` 保持旧版目标和记录检索行为。 |

指定范围后，响应的 `more` 提示哪些分类还有结果，单类分页把 `next` 原样传为下一次的 `after`。变更关键词或分类后重新从首页查。`unavailable` 列出失败分类，其他分类的结果仍能使用。关键词放在请求体里。笔记和公开记录的关键词上限是 120 字，待办和目标是 256 字。空关键词可查看今日待办、目标和最近笔记。记录需要至少一个字。

在仓库根目录构建前端，用装有 Playwright 的 Python 环境和本机 Chrome 运行。可选 `--screens` 保存合成账号的截图，`browser_search.py` 可用 `--output` 写出 JSON 明细。

```powershell
$python = Join-Path (Get-Location) 'apps\server\.venv\Scripts\python.exe'
& $python apps/server/scripts/browser_continuity.py
& $python apps/server/scripts/browser_search.py --rows 10000 --goals 2000 --repeats 5
& $python apps/server/scripts/browser_editor_paint.py --rows 10000 --repeats 5 --fresh
& $python apps/server/scripts/browser_editor_paint.py --rows 10000 --repeats 5 --all-notes
& $python apps/server/scripts/capability_audit.py --strict --browser
& $python apps/server/scripts/restart_smoke.py
```

`browser_continuity.py` 检查回执丢失、跨窗口转移、浏览器存储异常、编号复用、版本变化、误删拦截、分页、输入法、键盘遮挡与字号变化。Windows 上仅测试服务线程使用套接字选择器，避免浏览器取消请求后临时库无法释放。服务退出超时仍然算失败。使用 `--fresh` 时，每次进入知识库使用独立的 HTTP 缓存，编辑器正文显示耗时来自 Chrome Element Timing。使用 `--all-notes` 会先从最近 5 篇切到全部笔记的 50 行列表，打开第一篇，分别记录正文插入、两帧结束和文字可见三个时点。仅指定此参数时，多次访问沿用同一个浏览器缓存。

检索脚本的 `responseBytes` 是浏览器解码后的响应体字节数，页面耗时从输入事件量到目标元素出现后再经过两次动画帧。详见[本轮验收](../../test-reports/LifeOS-v2.9-端到端验收.md)。

## v2.8 接口与验收

继续使用原有数据库和备份格式。前后端应一起升级，以便显示配置中的小结时间、计划入口和复盘关联的待办。

| 接口 | 新增字段与行为 |
|---|---|
| `GET /api/today` 与 `GET /api/timeline?view=day` | `summary_schedule.generate` 为当日生成时刻，`recheck` 为次日补查时刻。两个字段均为服务所在电脑的本地时间，精确到分钟。 |
| `GET /api/today/focus` | `has_plan_tasks` 包括未关联目标的可执行叶子任务。它只决定是否显示入口，已安排和超出预算的任务仍由预览接口处理。 |
| `POST /api/goals/{goal_id}/review` | 当日已采纳且对应待办仍存在时，`action_id` 指向当前账户的待办。其他情况为空。 |
| `POST /api/entries` 与附件上传 | 沿用原有请求标识，实现同一表单重试。正文只接收当前分类的专属字段，其他分类草稿留在客户端直到保存或放弃。 |
| 普通记录的 409 冲突 | 同一账户重复使用已存普通记录的请求标识，但提交内容不同时，响应头 `X-LifeOS-Entry-Id` 提供已存编号。私密记录或隐私属性不一致时不提供。编辑冲突沿用原编号。用户点「核对版本」时才用 `GET /api/entries?entry_id=…` 读取已存内容。继续编辑后，`PUT` 仍校验核对时取得的 `expected_updated_at`。 |
| 附件重试 | 同一个 `upload_id` 必须对应同名、同内容的附件。私密附件先验证 PIN。找不到原文件或内容不符返回 409，保留原件和正文。 |

构建前端后，从仓库根目录运行。沿用上文的 Chrome 和 Playwright 环境。截图目录可省略。

```powershell
$python = Join-Path (Get-Location) 'apps\server\.venv\Scripts\python.exe'
& $python apps/server/scripts/browser_ui.py
& $python apps/server/scripts/browser_ui.py --screens .tmp-run/ui-review
```

`browser_ui.py` 启动隔离服务和触屏浏览器，检查六类草稿、对比度、响应丢失、并发修改、版本核对、附件失败和错选、私密内容、按需分包故障、浏览器返回、时间轴、弹窗、长标题和看板定位。13 个页面分别检查 16 种宽度。使用合成账号，禁用 Service Worker 并拦截外部浏览器请求。离线缓存和恢复另见 `browser_decisions.py` 与 `browser_workspaces.py`。运行结果见[本轮验收](../../test-reports/LifeOS-v2.8-端到端验收.md)。

## v2.7 接口与验收

下列接口均要求当前账户认证。保留旧版无分页读取及表单上传。

| 接口 | 行为 |
|---|---|
| `POST /api/search/quick` | 一次查询返回待办、目标、笔记、公开记录的快捷入口。正文参数 `q` 为空时只读近期项目。部分来源不可用时返回 `failed`，不接收 PIN。 |
| `GET /api/entries` | 保留列表和 `offset` 用法。分类连续翻页时，按创建时间和编号倒序读取，将末条的 `created_at` 和 `id` 一起作为 `before` 和 `before_id`。不能同时指定非零偏移量或单条编号。 |
| `POST /api/entries/search` | 可选 `limit` 为 1 至 100。把响应的 `next_after` 作为下页的 `after_id`。`compact` 用于公开标题，不能与 PIN 一起提交。记录页首批最多 30 条公开记录，另列用户主动解锁的命中。 |
| `GET /api/timeline` | 传 `limit` 时首批带全期 `overview`，相邻期使用 `prev` 和 `next` 两个日期。翻页使用 `next_cursor.at/id` 对应 `after_at/after_id`。后续页只返回条目和游标。时间和视图沿用首批参数。 |
| `GET /api/knowledge/library` 与 `GET /api/knowledge/notes` | 目录保留空领域、空笔记本、总数和前 50 条标题。后续页面或指定笔记本用 `notes`，可传 `folder_id`。当 `has_more` 为真，下一次同时传末条的 `updated_at` 和 `id` 作为 `before` 和 `before_id`。 |
| `GET /api/knowledge/search` | 保留只传 `q` 时最多 40 条的数组。传 `limit`（1 至 40）时返回 `notes` 和 `next_cursor`。下一页沿用关键词和页大小，并把游标中的 `before_title`、`before`、`before_id` 一起传回。标题命中排在正文命中前，同组按更新时间和编号倒序。 |
| `GET /api/stats/category/{category}` | 只聚合当前用户该主分类的公开记录，`days` 为含今日的本地自然日数，默认 30。返回总数、分钟、睡眠和饮食均值、最近十条标题。旧实现未应用所传的天数。 |
| `GET /api/goals/workspace` | 返回 `goals`、`tasks` 和 `week`，一次计算任务树进度。仍可单独读取各项。 |
| `GET /api/goals/weekly-patterns` | 返回四个已结束自然周和在多个周改过建议日期的星期几。确认草案时可传 `suggested_date`，后端重新核对所选方案。没有记录建议日的历史待办不进此项分母。 |
| `PUT /api/stats/import/preview` 与 `PUT /api/stats/import?conflict=restore` | 请求体是同一份本机备份文件的原始字节。预检返回 `space` 和 `digest`，确认时把摘要放在 `X-LifeOS-Preview`。缺少摘要返回 428，字节不同返回 409，空间不足返回 507。该摘要只核对两次上传的一致性。 |

预检按分区合并暂存、数据和索引、附件与图片的预计峰值，每个分区额外留 8 MiB。估算失败显示未知。磁盘状态会变化，写入时仍要处理空间耗尽和回滚。完整恢复要求新账户，包大小上限仍为 256 MiB。

在仓库根目录执行。先按上文准备 Chrome、Playwright 和生产版前端。各脚本自行建立临时数据。性能对照按顺序运行，避免并行构建干扰采样。

```powershell
$python = (Resolve-Path 'apps/server/.venv/Scripts/python.exe').Path
& $python apps/server/scripts/browser_workspaces.py
& $python apps/server/scripts/browser_reading.py
& $python apps/server/scripts/performance_audit.py --rows 100 --repeats 30
& $python apps/server/scripts/performance_audit.py --rows 10000 --repeats 30
& $python apps/server/scripts/performance_audit.py --rows 10000 --search-only --repeats 15
& $python apps/server/scripts/performance_audit.py --rows 100 --common-only --repeats 15
& $python apps/server/scripts/performance_audit.py --rows 10000 --common-only --repeats 15
& $python apps/server/scripts/performance_audit.py --rows 10000 --full-results --repeats 15
& $python apps/server/scripts/performance_audit.py --rows 10000 --category-only --repeats 30
& $python apps/server/scripts/performance_audit.py --rows 10000 --imports-only
& $python apps/server/scripts/browser_editor_paint.py --rows 100 --repeats 13
& $python apps/server/scripts/browser_retention.py --edits 30
& $python apps/server/scripts/browser_typing.py --rows 240 --keys 32
& $python apps/server/scripts/browser_typing.py --rows 1000 --keys 32
& $python apps/server/scripts/browser_performance.py --rows 100 --repeats 5 --first-only
& $python apps/server/scripts/browser_performance.py --rows 10000 --repeats 5 --first-only
& $python apps/server/scripts/browser_performance.py --rows 100 --repeats 5
& $python apps/server/scripts/browser_performance.py --rows 10000 --repeats 5
& $python apps/server/scripts/restore_scale.py --mib 252
```

`--search-only` 只测高命中时的三种首批请求。`--common-only` 包含 12 个常用 GET 请求、单一命中、两字和三字未命中。`--full-results` 比较相同的完整返回并校验每条内容。`--category-only` 统计合成数据覆盖的完整 1,460 天。比较旧版时将 `performance_audit.py`、`browser_performance.py` 和 `browser_typing.py` 放到对应版本的同名目录，在其源码和前端构建下加 `--legacy` 运行。该参数只切换请求参数和断言，无法把当前程序切回旧版。

浏览器记录操作到目标 DOM 就绪的 `ready_ms`，并在之后等待两次动画帧，得到近似可见延迟 `ms`。两版都以 `--first-only` 执行相同操作。省略该参数时，当前版还会在记录、时间轴和笔记中继续读一页。另计首次访问传输量、Chrome 进程 CPU 时间、打开正文及编辑器可以输入的时间。首次编辑需加载本地组件，可查看 `samples.editor[0]`。默认流程阻止 Service Worker 以分开测量首次访问和离线缓存。

`browser_editor_paint.py` 用 Chrome Element Timing 测量点击编辑到可见正文段落呈现的时间。`open` 为打开页面后首次进入编辑，`reopen` 为同页放弃未修改的内容后重开。独立进程首次加载单独记录。复现时两版都使用同一份脚本，和 `browser_performance.py` 放在同一个目录，不加 `--legacy`。每版运行两次，第二次交换顺序，去除各次第一个样本后合并比较 `render_ms`。

单独运行 `browser_retention.py`，在同一页面连续打开并退出编辑器 30 次，核对正文和图标。脚本仅对本次启动的 Chrome 会话请求垃圾回收，在退出后以及空闲 5 秒后分别采样。不要把这些读数混入常规测速。

`browser_typing.py` 在两版先装入相同条数，逐字核对本机草稿和刷新恢复。`browser_reading.py` 另测真实滚动、跳转报告、重试、键盘焦点、笔记位置恢复、配置加载失败和编辑脚本延迟。见[本轮对照记录和限制](../../test-reports/LifeOS-v2.7-端到端验收.md)。

### 复现 v2.6 运行基线

基线是本机 v2.6 工作区。仓库里没有对应的完整提交。下面的[准备脚本](../../test-reports/v2.7/prepare_baseline.py)只向一个不存在的新目录写文件。它读取本地提交 `660b9ef`，应用随报告保存的运行源码差异，并复制测量脚本。它不读取现用数据库，也不修改 Git 索引。备好原有 Python 环境和同一版本的 Node 依赖，在仓库根目录执行。

```powershell
$python = (Resolve-Path 'apps/server/.venv/Scripts/python.exe').Path
$baseline = Join-Path $env:TEMP ("lifeos-v26-" + [guid]::NewGuid().ToString('N'))
& $python test-reports/v2.7/prepare_baseline.py $baseline
if ($LASTEXITCODE) { throw "无法准备基线" }
Push-Location (Join-Path $baseline 'apps/web')
try {
    npm.cmd ci
    if ($LASTEXITCODE) { throw "依赖安装失败" }
    npm.cmd run build
    if ($LASTEXITCODE) { throw "构建失败" }
} finally {
    Pop-Location
}
& $python (Join-Path $baseline 'apps/server/scripts/performance_audit.py') --legacy --rows 10000 --search-only --repeats 15
```

同一份 `browser_retention.py` 与 `browser_editor_paint.py` 可在两版直接运行。常用接口和高命中查询的对照分别跑四轮，交替版本顺序。浏览器全部操作的百条样本也按交替顺序取四组，每组五轮。复现目录用于测试，结束后可以清理。

## v2.5–v2.6 接口与验收

当前版本为 2.6.0。启动补列和补表不要求导出再导入。先保留升级前的本机数据副本，恢复测试只在独立目录运行。所有接口以当前账户为范围。

| 操作 | 接口 | 关键约束 |
|---|---|---|
| 查询与编辑 | `GET /api/actions/browse`、`POST /api/actions`、`PUT /api/actions/{id}` | 搜索和日期浏览无排程副作用。新建用 `request_id` 标识一次提交，改动带 `version`。不要把同一个请求编号用于不同内容。 |
| 排程 | `GET /api/today/plan-preview`、其下 `POST /suggest` 与 `POST /confirm` | 本机预览后按需发送任务标题。确认时复核日期、任务、目标和容量，沿用用户核对的结果。保留旧的自动排程接口。 |
| 分两天做 | `POST /api/today/adjust/preview`、`POST /api/today/adjust/confirm` | `splits` 中每种方案各有自己的确认凭据。当日可撤销未改变的两段安排。只完成今日部分时调用 `POST /api/actions/{id}/continue-reserved`，全部完成时显式确认 `finish_all`。 |
| 分段计时 | `GET/POST /api/actions/{id}/sessions`、`PUT /api/actions/{id}/sessions/{segment}` | 先暂停再保存。原样重试不重复记时，改了日期、分钟数或提示需要重新核对。带版本修改，分钟数为空代表移除该段。 |
| 等待 | `POST /api/actions/{id}/wait`、`POST /api/actions/{id}/resume` | 可设查看日期。等待与待决定分开。离开等待后可重新安排。 |
| 本周成果 | `PUT /api/today/focus`、`GET /api/goals/weekly-results?week_start=YYYY-MM-DD` | 自然周从周一开始，支持本周和前 52 周。显式选择保留步骤。当前周返回下周各日安排，手动改期或新增携带 `next_week` 的周一日期，写入前复核余量。 |
| 周期报告 | `POST /api/timeline/reports/generate`、`PUT /api/timeline/reports/{type}/{key}` 及 `POST .../restore` | 首次生成可直接保存。替换时比较候选、核对原版本，支持恢复上一版。 |

**本机备份**　v4 包含分段用时和每周成果步骤，v1、v2、v3 仍可完整恢复各自已有的数据。旧包不会凭标题推断循环系列、成果归属和分段。恢复的计时均暂停。可读目标 ZIP 另含 `分段用时.csv`，其中没有续做提示、等待原因或确认凭据。

**专项回归**　`browser_reliability.py` 在独立 Chrome 会话中覆盖回执丢失、搜索、目标暂停、排程、跨日安排、等待、报告、周回顾和下周安排，可选 `--screens <目录>` 保存合成页面截图。`capability_audit.py --strict` 的大样本使用 1 万条记录、1 万条待办、2 万段投入。严格检查实际分钟数、恢复及完整性，性能观测只作比较。运行方法见下方复跑步骤。

## v2.4 接口与验收

v2.4 把产品路线中的 v2.2、v2.3 与 v2.4 合并为一次本地升级。开发环境仍由单个服务进程管理 SQLite 和调度任务，线上模型按需使用。

| 用户操作 | 接口 | 需要保持的约束 |
|---|---|---|
| 拆解与保存 | `POST /api/plans/preview`、`POST /api/plans/confirm` | 按来源和当天日期校验预览。确认时提交原凭据与勾选项，重试返回首次结果 |
| 查看与撤销 | `GET /api/plans/history`、`POST /api/plans/{key}/undo` | `adjustments=true` 查时间调整。撤销返回已处理位置及保留原因，不跨账户 |
| 本周成果与交付说明 | `GET/PUT /api/today/focus`、`PUT /api/today/focus/result` | 更新要带当天日期和已有版本。交付说明与完成待办各自确认 |
| 目标复盘 | `POST /api/goals/{id}/review` | 默认本地汇总，`?ai=true` 可附带最多五个记录编号和版本。引用只接受本次选中的有效来源 |
| 重排今天 | `POST /api/today/adjust/preview`、`POST /api/today/adjust/confirm` | 使用本机日期和两天的分钟数。确认重新核对约束。只允许在当天撤销未变更项 |
| 计时 | `GET /api/today/timer`、`POST /api/today/timer/{start,pause,resume,discard}`、`POST /api/actions/{id}/finish-timer` | 开始时传待办编号，之后传计时版本。暂停并核对分钟数后才完成。恢复时更换版本 |
| 整理暂存 | `POST /api/inbox/confirm` | 传原账户编号、创建时间和请求编号。只在确认时写入待办、普通记录或笔记。重复确认返回同一回执 |
| 阅读资料 | `GET /api/goals/{id}/export` | 返回限本账户的明文 ZIP，文字内容上限 128 MiB。单目标可读资料包不接受为恢复输入 |

### 升级与备份

首次启动通过 `init_db` 补齐五张表。账户备份格式升级至 v3，预览列出计划批次与调整、每周成果、计时和收件箱回执数。旧包缺少的新数据保持为空。备份冻结计时副本，运行中的原计时继续。完整恢复要求目标账户没有业务数据，先校验版本和表，再重建外键、附件路径和公开记录索引。

### 复跑步骤

按上面的隔离策略运行全量 pytest 和浏览器验收。构建前端且 Chrome 与 Playwright 可用时，在仓库根目录额外运行下列命令。验收只使用临时数据，模型通过回环地址模拟，本地备份测试拦截外部连接。

```powershell
$python = Join-Path (Get-Location) 'apps/server/.venv/Scripts/python.exe'
npm.cmd --prefix apps/web test
npm.cmd --prefix apps/web run build
& $python apps/server/scripts/browser_e2e.py
& $python apps/server/scripts/browser_decisions.py
& $python apps/server/scripts/browser_reliability.py
& $python apps/server/scripts/browser_ai_e2e.py
& $python apps/server/scripts/capability_audit.py --strict
& $python apps/server/scripts/capability_audit.py --browser --strict
& $python apps/server/scripts/restart_smoke.py
& $python apps/server/scripts/upgrade_smoke.py
```

`browser_decisions.py` 使用合成账户和固定模型回包，覆盖 320、390、1280 像素宽度、无模型开局、选择性撤销、重排与计时、真正的浏览器断网模式、丢失回执、切换账户和解压核对。可选参数 `--screens <本轮临时目录>` 输出走查截图。严格模式有不达标项时退出码为 1。性能数字是同机样本，未作为硬性门槛。服务启动时使用内联迁移，新建 goal_snapshots，并为目标、记录、日小结和周期报告补齐字段。版本 2 的账户备份包含快照、奖励、兑换和自定义成就。版本 1 的包按原内容恢复并在预览中列出缺失表。

升级测试要求本地 Git 历史包含 v1.5 提交 `f476397`、v1.6 提交 `303204a`、v1.7 提交 `cf300d7`、v1.8 提交 `d177bc6`、v1.9 提交 `2153b7a`、v2.0 提交 `2673c8c` 和 v2.1 提交 `660b9ef`。脚本在临时目录还原旧版源码并创建样本，验证原库升级和旧包导入。v1.6 为账户增加每日预算，为目标快照增加采纳时的进度数据，为本机备份增加演练状态与校验值。v1.6 至 v2.1 使用 v2 格式，缺少这些字段的旧包可继续恢复。

v1.7 移除备份上传。升级脚本只在隔离的历史版本使用旧接口创建样本，随后检查原地迁移和导入结果。当前版本的备份设置只接受布尔字段 `auto_enabled`。每周草案、预算建议和停滞检测均使用本机数据。

v1.8 为 actions 表增加首次计划日期、首次预计分钟数和实际分钟数。旧库和旧包会保留空值。专项验收覆盖首次计划保留、跨账户拒绝、重启与恢复后用时一致、实际用时预算推荐、目标快照和习惯去重。能力检查对 100 条和 1 万条待办分别测量近 90 天执行分析的接口耗时。

v1.9 复用原有待办、目标快照与本机备份表。新增 `app/tests/test_adaptive.py` 覆盖估时与预算、星期分配、持续投入提醒、复盘效果分组与个人恢复包。浏览器测试只在本轮临时库中构造 4 周的历史样本。升级脚本分别验证 v1.5 至 v1.8 的原地升级和备份导入，并为每个样本执行个人恢复检查。

v2.0 新增 `app/tests/test_workspace.py`，覆盖目标提醒只读、跨账户校验、私密记录隔离、资料分页与恢复、周计划改期和估时误差。启动时自动补齐 `entries` 和 `knowledge_notes` 的目标字段，以及 `actions` 的周次和估时来源。备份格式仍为 v2。升级脚本另用 v1.9 私密与普通记录混合的旧包检查导入。严格模式新增万条记录与万条待办的个人恢复演练，用数量和校验结果判定通过。

v2.1 新增 `app/tests/test_long_term.py` 与 `app/tests/test_restore_files.py`。覆盖跨年与闰日、目标快照可比性、预算余量、账户隔离、大附件分块处理、目标文件冲突、导入回滚及重试。`restart_smoke.py` 仅在隔离副本的子进程内中断恢复，重启后核对提交前后两种结果。升级脚本新增 v2.0 资料关联的原地升级与旧包导入。重启或测试前请确保没有其他服务进程共用同一数据目录。
