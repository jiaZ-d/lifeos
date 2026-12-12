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

// 各分类专属字段：key -> [中文名, 输入类型]
export const CATEGORY_FIELDS = {
  work: { minutes: ['耗时（分钟）', 'number'] },
  routine: { sleep_hours: ['睡眠（小时）', 'number'] },
  diet: { meal: ['餐次', 'text'], health: ['健康度（1-5）', 'number'] },
  study: { minutes: ['学习（分钟）', 'number'], subject: ['主题', 'text'] },
  exercise: { type: ['运动类型', 'text'], minutes: ['时长（分钟）', 'number'], intensity: ['强度', 'text'] },
  social: { occasion: ['场合', 'text'] },
}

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
  const [y, m, d] = String(value).slice(0, 10).split('-').map(Number)
  const date = new Date(y, m - 1, d)
  if (Number.isNaN(date.getTime())) return String(value)
  return `${m} 月 ${d} 日 周${WEEKDAY_CN[date.getDay()]}`
}

// 后端的周期是「左闭右开」[start, end)：转成可读的闭区间，单日只显示一个日期。
export function formatRange(start, end) {
  if (!start || !end) return formatDate(start)
  const [y, m, d] = formatDate(end).split('-').map(Number)
  const last = new Date(Date.UTC(y, m - 1, d) - 86_400_000).toISOString().slice(0, 10)
  return last === formatDate(start) ? formatDate(start) : `${formatDate(start)} ~ ${last}`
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
