// 共享常量与格式化：分类、维度、层级、日期。页面一律从这里取中文名和日期写法。
export const CATEGORIES = [
  ['work', '工作', 'briefcase'],
  ['routine', '生活作息', 'moon'],
  ['diet', '饮食', 'utensils'],
  ['study', '学习', 'book'],
  ['exercise', '锻炼', 'activity'],
  ['social', '社交', 'friends'],
]
export const CATEGORY_CN = Object.fromEntries(CATEGORIES.map(([k, label]) => [k, label]))

export const DIMENSION_CN = { growth: '成长', career: '职业', health: '健康', finance: '财务', relationship: '关系' }

export const GRANULARITY_CN = { year: '子目标', month: '月度规划', week: '周任务' }

export const CONFIDENCE_CN = { low: '低', medium: '中', high: '高' }

export const MINUTES_OPTIONS = [15, 30, 45, 60]

// 日期写法分三级：日期 YYYY-MM-DD；时间戳「YYYY-MM-DD HH:mm」；同一行里的简短时间「MM/DD HH:mm」。
export function formatDate(value) {
  if (!value) return ''
  return String(value).slice(0, 10)
}

export function formatDateTime(value) {
  if (!value) return ''
  const d = new Date(value)
  if (Number.isNaN(d.getTime())) return String(value)
  const two = (n) => String(n).padStart(2, '0')
  return `${formatDate(value)} ${two(d.getHours())}:${two(d.getMinutes())}`
}

export function formatDayTime(value) {
  const d = new Date(value)
  if (Number.isNaN(d.getTime())) return String(value)
  const two = (n) => String(n).padStart(2, '0')
  return `${two(d.getMonth() + 1)}/${two(d.getDate())} ${two(d.getHours())}:${two(d.getMinutes())}`
}

const WEEKDAY_CN = '日一二三四五六'

// 「12 月 12 日 周六」：页面标题和周期标题用这种写法。
export function formatDateCN(value) {
  if (!value) return ''
  const date = new Date(formatDate(value) + 'T00:00:00Z')
  if (Number.isNaN(date.getTime())) return String(value)
  return `${date.getUTCMonth() + 1} 月 ${date.getUTCDate()} 日 周${WEEKDAY_CN[date.getUTCDay()]}`
}

// 后端的周期是「左闭右开」[start, end)：转成可读的闭区间，单日只显示一个日期。
export function formatRange(start, end) {
  if (!start || !end) return formatDate(start)
  const stop = Date.parse(formatDate(end) + 'T00:00:00Z')
  if (!Number.isFinite(stop)) return formatDate(start)
  const last = new Date(stop - 86_400_000).toISOString().slice(0, 10)
  return last === formatDate(start) ? formatDate(start) : `${formatDate(start)} ~ ${last}`
}

export function gapText(gap) {
  if (gap == null) return '未设期限'
  if (gap === 0) return '符合进度'
  return `${gap < 0 ? '落后' : '领先'} ${Math.abs(gap)} 个百分点`
}

export function summarySchedule(schedule) {
  if (!schedule) return '有活动时自动生成小结，保留已有内容。'
  return '有活动时，每天 ' + schedule.generate + ' 生成小结，次日 ' + schedule.recheck + ' 补查。已有小结会保留。'
}

// 小结和周期报告的正文自带「今日小结 / 周报 …」标题，和卡片标题重复，展示时去掉。
export function summaryBody(content) {
  return String(content || '').replace(/^#{1,6}\s*(今日小结|周报|月报|年报)\s*.*\n+/, '')
}

// 截止日的辅助文案："还剩 N 天" / "已过期 N 天"
export function deadlineHint(date) {
  const day = formatDate(date)
  if (!day) return null
  const diff = Math.round((new Date(day + 'T00:00:00') - new Date(new Date().toDateString())) / 86_400_000)
  if (diff === 0) return '今天到期'
  if (diff > 0) return `还剩 ${diff} 天`
  return `已过期 ${-diff} 天`
}

export function localDate(date = new Date()) {
  const twoDigits = (value) => String(value).padStart(2, '0')
  return [date.getFullYear(), twoDigits(date.getMonth() + 1), twoDigits(date.getDate())].join('-')
}
