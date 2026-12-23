// Local shortcuts use calendar dates, including across year boundaries.
const weekdays = '一二三四五六日'
const dates = { 今天: 0, 明天: 1, 后天: 2, 大后天: 3 }
const two = n => String(n).padStart(2, '0')

function offsetDate(today, days) {
  const date = new Date(today.getFullYear(), today.getMonth(), today.getDate() + days)
  return [date.getFullYear(), two(date.getMonth() + 1), two(date.getDate())].join('-')
}

function number(word) {
  if (!word) return 0
  if (/^\d/.test(word)) return Number(word)
  if (word === '两') return 2
  const digit = char => '零一二三四五六七八九'.indexOf(char)
  const [tens, units] = word.split('十')
  if (units === undefined) return digit(word)
  return (tens ? digit(tens) : 1) * 10 + (units ? digit(units) : 0)
}

const amount = '(?:\\d+(?:\\.\\d+)?|[一二三四五六七八九]?十[一二三四五六七八九]?|[一二两三四五六七八九])'
const duration = new RegExp('(?<![\\d.一二两三四五六七八九十百])(?:半(?:个)?小时|(' + amount +
  ')\\s*(?:个)?(半)?小时(?:\\s*(半|(?:零)?' + amount + '\\s*分钟))?|(' + amount + ')\\s*分钟)')

export function parseQuickInput(raw, today = new Date()) {
  let text = String(raw || '').trim()
  let minutes = null
  let date = null
  let recurrence = null
  const relative = text.match(/大后天|后天|明天|今天/)
  if (relative) {
    date = offsetDate(today, dates[relative[0]])
    text = text.replace(relative[0], ' ')
  }
  const week = text.match(/(每|下下|下|本|这)?(?:星期|周)([一二三四五六日天])/)
  if (week && (!date || week[1] === '每')) {
    const target = weekdays.indexOf(week[2] === '天' ? '日' : week[2])
    const current = (today.getDay() + 6) % 7
    const delta = target - current
    const offset = week[1] === '下下' ? delta + 14 : week[1] === '下' ? delta + 7
      : week[1] === '本' || week[1] === '这' ? delta : (delta + 7) % 7
    if (week[1] === '每') recurrence = 'weekly'
    date = offsetDate(today, offset)
    text = text.replace(week[0], ' ')
  }
  const time = text.match(duration)
  if (time) {
    const extra = time[2] || time[3] === '半' ? 30 : number(time[3]?.replace(/^零|\s*分钟$/g, ''))
    minutes = Math.round(time[0].startsWith('半') ? 30 : number(time[1]) * 60 + extra + number(time[4]))
    text = text.replace(time[0], ' ')
  }
  const repeat = text.match(/每天|每日|每周|每星期|每月/)
  if (repeat && !recurrence) {
    recurrence = ({ 每天: 'daily', 每日: 'daily', 每周: 'weekly', 每星期: 'weekly', 每月: 'monthly' })[repeat[0]]
    text = text.replace(repeat[0], ' ')
  }
  return { title: text.replace(/\s+/g, ' ').trim(), minutes, date, recurrence }
}

// A quick record keeps the author's full text. Suggestions can be changed before saving.
export function parseRecord(raw) {
  const content = String(raw || '').trim()
  const category = [
    ['exercise', /锻炼|运动|跑步|慢跑|健身|游泳|骑行|瑜伽/],
    ['diet', /饮食|早餐|午餐|晚餐|早饭|午饭|晚饭/],
    ['study', /学习|读书|阅读|上课|复习|背单词/],
    ['social', /社交|聚会|朋友|聚餐/],
    ['routine', /作息|睡觉|睡眠|起床|午休|生活/],
    ['work', /工作|开会|项目|会议|开发/],
  ].find(([, pattern]) => pattern.test(content))?.[0] || 'routine'
  return { category, content, minutes: parseQuickInput(content).minutes }
}

export const RECURRENCE_CN = { daily: '每天', weekly: '每周', monthly: '每月' }
