// Shared destinations for the sidebar, workspaces and command palette.
const today = ['/', '今日', 'today']
const agenda = ['/agenda', '待办安排', 'calendar']
const goals = ['/goals', '目标', 'goal']
const board = ['/board', '看板', 'board']
const projections = ['/projections', '未来推演', 'projections']
const records = ['/records', '记录', 'records']
const knowledge = ['/knowledge', '知识库', 'knowledge']
const timeline = ['/timeline', '时间轴', 'timeline']
const stats = ['/stats', '统计', 'stats']
const settings = ['/settings', '设置', 'settings']
const week = ['/stats?view=week&current=1', '周回顾', 'calendar']
const long = ['/stats?view=long', '月季回顾', 'stats']

export const NAV = [
  ['行动', [today, agenda, goals, board]],
  ['沉淀与回顾', [records, knowledge, timeline, stats]],
  ['规划与设置', [projections, settings]],
]
export const SPACES = [
  ['今日', 'today', [today]],
  ['计划', 'calendar', [agenda, goals, board, projections]],
  ['资料', 'records', [records, knowledge]],
  ['回顾', 'stats', [week, long, timeline, stats]],
]
export const ACCOUNT_NAV = [['账户', [settings]]]
export const NAV_ITEMS = [agenda, today, goals, board, records, knowledge, timeline, stats, week, long, projections, settings]
