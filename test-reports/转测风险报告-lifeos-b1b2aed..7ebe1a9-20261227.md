# 转测风险报告 - lifeos

> **对比基准**　`b1b2aed`（2026-12-26 LifeOS v2.4.0 local source snapshot）→ `7ebe1a9`（2026-12-27 LifeOS v2.6.0 local source snapshot）
>
> **分析对象**　`git diff b1b2aed 7ebe1a9` 的工作区源码净差异。原仓库 HEAD 为 `660b9ef`。基线包含开始本轮前已存在的 v2.4 工作区改动。哈希仅标识本次隔离分析快照，不是主仓库提交。
>
> **变更规模**　2 次临时快照提交，共 80 个文件（18 新增，62 修改），新增 3,966 行，删除 681 行。
>
> **涉及提交人**　Local workspace snapshot（2）。这是临时仓库的统一标记，无法按此归属到实际开发者。
>
> **分析时间**　2026-12-27 00:32（UTC+8）　**外部用例集**　未配置。按用户要求复用仓库用例并补测缺口。

## 1. 结论摘要

**整体回归风险高，已运行的验证通过。** 变化涉及历史数据解释和跨日写入。优先复测 lifeos 的本机迁移与恢复、跨日投入与容量、任务完成判定与重复提交。风险最高的是旧备份能预览但无法恢复，或恢复后时间和成果对应错误。已经实测旧版恢复、重复提交、恢复中断与四万条业务数据的演练。仍缺真机后台、长时间跨周和接近导入上限的多附件压力样本。详见[验收结果](LifeOS-v2.6-端到端验收.md)。

## 2. 变更概览

### lifeos

| 提交人 | 提交数 | 主要变更内容 |
|---|---:|---|
| Local workspace snapshot | 2 | `1012757` 记录 v2.5 进度、搜索、排程与报告修复。`7ebe1a9` 记录 v2.6 计时、等待、多步成果、跨日容量、备份与验收 |

80 个文件中，后端应用 40 个（含 10 个测试文件），后端脚本 3 个，Web 32 个，另有项目配置及说明 5 个。两个阶段共同改过的文件只计一次。

## 仓库：lifeos

### 变更功能点

下表中 `api/` 和 `services/` 相对 `apps/server/app/`，前端页面和组件相对 `apps/web/src/`。提交人一栏的“快照”指上面的 Local workspace snapshot。

| # | 功能点 | 变更类型 | 模块 | 代码变更依据 | 提交人 | 风险 |
|---|---|---|---|---|---|---|
| 1 | 完成一次排程与验收分开 | 修复 | 任务和目标 | `services/progress.py` 的 Progress 按 session_only 分组，needs_confirmation 处理退回。清单仍按验收步骤计算 | 快照 | 高 |
| 2 | 同一次添加只保存一次，同名循环独立 | 修复 | 待办与收件箱 | `api/tasks.py` 的 create_action、_spawn_recurrence，`api/inbox.py` 检查回执类型。按账户、系列和期次去重 | 快照 | 高 |
| 3 | 未来安排与纠错 | 新增 | 查询、目标与看板 | `api/tasks.py` 的 browse_actions、update_action，`pages/Agenda.jsx`、`components/CommandPalette.jsx` 共用只读查询 | 快照 | 中 |
| 4 | 报告可比较和恢复，私密内容不参与 AI | 修复 | 报告、记录与授权 | `api/timeline.py` 对照版本、周期和内容摘要。`components/PeriodReport.jsx` 处理草稿和候选，`pages/Records.jsx` 统一授权默认值 | 快照 | 高 |
| 5 | 人工确认排程、按批撤销 | 新增 | 计划 | `api/daily_plan.py` 和 `services/plan_receipts.py` 确认时复算并验证来源。撤销排除有执行或关联的项目 | 快照 | 高 |
| 6 | 保存分段、跨日续做、等待 | 新增 | 计时与状态 | `api/continuity.py` 的 save_progress、correct、wait_for_input、resume。`services/effort.py` 的 readings 按日期合并旧版总数和分段 | 快照 | 高 |
| 7 | 分两天做、覆盖今日余量 | 新增 | 预算 | `services/adjustments.py` 的 preview 输出两种方案。`api/adjustments.py` 持锁复算，`services/planning.py` 跨日时合回未确认估时 | 快照 | 高 |
| 8 | 多步成果、同周回顾和下周一步 | 新增 | 成果 | `api/focus.py` 的 choose，`services/workspace.py` 的 step_map，`services/weekly.py` 的 retrospective，`api/plan_writes.py` 的 check_next_week | 快照 | 高 |
| 9 | 账户恢复和可读资料 | 迁移 | SQLite、备份与导出 | `models.py`、`db.py`、`services/backup.py` 的 restore_snapshot 识别 v4 并重映射关联。可读资料仅含本目标的分段日期与分钟 | 快照 | 高 |
| 10 | 小结局部失败，可继续用待办 | 修复 | 今日与统计 | `pages/Today.jsx` 分开加载小结和待办，`services/summaries.py`、`api/stats.py` 从当日口径排除等待项 | 快照 | 中 |

### 影响范围

**直接影响**　今日待办、计时、搜索、目标、看板、时间轴、报告、周回顾、账户导出恢复与删除都可读取或更新这些字段。已存在的本机实例首次启动会执行增量迁移。

**间接影响与调用依据**

- MCP 的 `api/mcp_server.py` 复用 `api/tasks.py` 的 complete_action。带预留的待办缺少明确整条完成意图时拒绝，请在今日页确认进展。
- `services/progress.py` 的 goal_list 由 `api/tasks.py`、`api/reviews.py` 和 `services/summaries.py` 调用。历史进度解释变化会同时影响看板和复盘。
- `services/backup.py` 的 restore_snapshot 同时用于 `api/stats.py` 手工恢复和 `services/drill.py` 恢复演练。inspect_snapshot 还被 `services/backup_auto.py` 使用。新增表需要同时纳入 `api/auth.py` 账户清理。
- `services/workspace.py` 的 week_intention 同时供 `api/focus.py` 与 `services/weekly.py` 使用。任务撤销又通过 `services/plan_receipts.py` 查询 WeekStep。旧步骤即便不再是当前重点，仍需保留。
- `services/execution.py`、`services/review_evidence.py` 和 `services/weekly.py` 读取按投入日累计的分钟。原估和完成后总数还由 `services/adaptive.py`、`services/long_term.py` 等使用，日期口径不能混合。
- `pages/Agenda.jsx` 和 `components/CommandPalette.jsx` 共用 browse_actions，搜索只读、账户过滤、跨日预留展示必须一起验证。

### 重点测试模块与风险

| 模块 | 风险等级 | 风险原因与证据 | 主要提交人 | 建议测试重点 |
|---|---|---|---|---|
| 1 本机备份、迁移和恢复 | 高 | `services/backup.py` 按版本分支并重写外键。开发中复现 v3 可预览却无法完整恢复，已修复 | 快照 | 旧库二次启动，v3 恢复，v4 缺表，跨账户重映射，中断前后文件一致性 |
| 2 分段投入与跨日容量 | 高 | `api/continuity.py`、`services/adjustments.py` 同时处理计时版本、实际用时和两天容量。开发中复现同一次请求改变剩余时间却返回成功，已修复 | 快照 | 计时重放、跨午夜、重新确认、等待、提前完成、预算变化和单段删除 |
| 3 完成条件、回执与撤销 | 高 | `services/progress.py` 重新解释任务状态，`services/plan_receipts.py` 撤销时需排除已有关联。开发中复现早期步骤被撤销，已修复 | 快照 | 手动步骤和单次推进混合，循环与重开，响应丢失，保留已执行或成果引用项 |
| 周报与授权 | 高 | `api/timeline.py` 把总数与获准条目分开，候选还要核对已有版本 | 快照 | 两窗口同时编辑，私密与未授权记录，撤销采用与恢复上一版 |
| 只读入口、可用性 | 中 | `pages/Today.jsx`、`components/TimeAdjustment.jsx` 和 `components/WeekResults.jsx` 分开请求并允许重新提交 | 快照 | 503、断网、取消改期、目标暂停、320 像素宽度和键盘操作 |

### 测试用例分析

> 未配置外部用例集。仓库以 `apps/server/app/tests/`、`apps/server/scripts/` 和 `apps/web/scripts/parse.test.mjs` 为准。根据实际断言、调用接口和用户路径匹配。以下文件名或函数名作为可追溯标识。

**重点回归用例**

| 用例编号 | 标题 | 对应变更点 | 回归原因 |
|---|---|---|---|
| `test_action_reliability.py` | 推进、退回、同名循环、提交重试和只读查询 | 1–3 | 保证跨页面进度和系列身份 |
| `test_report_protection.py` | 候选采用、过期提交、恢复版本和发送范围 | 4 | 保护手工编辑和授权 |
| `test_daily_proposals.py`、`test_plan_receipts.py` | 本机提案、真实写入后的重试、选择性撤销与来源变化 | 2、5 | 避免重复添加、误删后续工作 |
| `test_continuity.py`、`test_split.py` | 跨日投入、等待、重开、预留与预算 | 6–8、10 | 防止漏计、重复计时和挤占下日容量 |
| `test_next_step.py` | 同周读取与直接安排下一步 | 8 | 日期、所有权、版本和并发容量 |
| `test_reliability_restore.py`、`test_readable_inbox.py` | 旧包、损坏包、身份重映射、可读 ZIP | 2、5、9 | 修复早期步骤丢失并检查未授权资料隔离 |
| `browser_reliability.py`、`browser_decisions.py` | 键盘、窄屏、真实浏览器离线和服务错误注入 | 1–10 | 单项后端测试无法验证客户端重试和界面状态 |
| `test_llm_real.py`、`browser_ai_e2e.py --live` | 合成资料调用现有在线模型 | 4、5 | 校验授权、实际接入、缓存和确认时不再生成 |

**需更新用例**

| 用例编号 | 标题 | 过时原因与处理 |
|---|---|---|
| `test_tasks.py::test_rollover_and_debt` | 第三次被动顺延 | v2.6 单列 rollover_count，已同时准备被动和总顺延计数 |
| `browser_e2e.py` | 改期、排程、完成、备份预览 | v2.5 合并预览入口，v2.6 撤销完成保留实际用时。已更新交互及 v4 表数量断言 |
| `test_readable_inbox.py` | 混合备份 | v2.6 使用 v4 并清理新表，旧 v3 独立恢复用例保留 |
| `capability_audit.py` | 大样本恢复 | v2.6 增加 20,000 个投入分段并严格比较日期窗口，原两张万条表检查保留 |

**需补充用例**

| 建议用例标题 | 优先级 | 覆盖的变更点与风险 | 步骤要点与预期 |
|---|---|---|---|
| 多附件接近上限及剩余空间不足 | P1 | 9，`services/backup.py`、`restore_files.py` | 在有空间配额的隔离卷准备临近 256 MiB 的有效包，模拟恢复时空间不足。验证原库、原备份不变，临时文件可回收 |
| 真机挂起与跨周唤醒 | P1 | 6–8，`FocusTimer.jsx` 与 `services/planning.py` | 周日用实际手机开始计时，后台挂起或断网，周一恢复。检查只保留一段计时、日期由用户核对、无重复提醒 |
| 连续四周的成果归属 | P2 | 8，`api/focus.py` 与 `services/workspace.py` | 在本人同意的试用中多次换重点和成果，核对留存步骤、主动续做与被动顺延。记录纠错次数及用户理解偏差 |

## 测试建议（整体）

1. 先用独立副本建立两账户数据，至少包含同名重复待办、手工总用时、暂停的计时、普通和私密记录。验证完整恢复和账号隔离后再验证状态变更。
2. 然后验收两天预留、冲突后重算、历史步骤保留、重开和周回顾。最后模拟响应丢失和切换账户，并在单独授权的环境验证外部模型。
3. 发布前检查迁移后的完整性、回执不重复、用时不双计、报告不覆盖、授权范围正确。升级时先保留可回退的数据副本，避免旧前端与新服务混用。

## 附：分析方法说明

- 来源为本轮开始及完成时的工作区源码，范围为 `apps/`、`docs/` 和 `README.md` 中可由 Git 列举的文件。排除用户数据、私有设置、构建目录和交付报告。两份端点间的 `git diff`、`--name-status`、`--numstat` 和 `--stat` 用于确认净变化。`git log`、`shortlog` 及逐文件归属查询仅识别快照。主仓库无新增提交，清理临时目录后不能用主仓库直接检出这些快照。
- 净变化合计 4,647 行。全量核对文件清单，按用户路径检查关键差异和调用方。对长文件 `api/tasks.py`、`styles.css` 按改动函数、样式区块和 Chrome 场景抽查。通过 `git grep` 追踪状态、备份恢复、计时、计划确认及前端调用。没有把全部改动当作逐行独立审计。
- 故障与性能实测见[验收记录](LifeOS-v2.6-端到端验收.md)。风险等级反映影响面和出错后果。补充用例是尚未实测的情境，不能据此断定这些情境已有缺陷。
