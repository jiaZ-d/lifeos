// 今日输入的快捷语法：「慢跑 5 公里 明天 45分钟 每天」→ 自动拆出日期、时长与循环。
// 解析是增量的：匹配到的片段从标题里移除，没匹配到就保持原样。
export function parseQuickInput(raw) {
  let text = ` ${String(raw || "").trim()} `
  let minutes = null
  let date = null
  let recurrence = null

  // 时长：45分钟 / 1小时 / 1.5小时（上限 240 分钟，与后端一致）
  const minutesMatch = text.match(/(\d+(?:\.\d+)?)\s*(分钟|小时)/)
  if (minutesMatch) {
    minutes = Math.min(240, Math.round(parseFloat(minutesMatch[1]) * (minutesMatch[2] === "小时" ? 60 : 1)))
    text = text.replace(minutesMatch[0], " ")
  }

  // 相对日期：今天 / 明天 / 后天 / 大后天
  const dayWords = { 今天: 0, 明天: 1, 后天: 2, 大后天: 3 }
  for (const [word, offset] of Object.entries(dayWords)) {
    if (text.includes(word)) {
      date = offsetDate(offset)
      text = text.replace(word, " ")
      break
    }
  }

  // 周X / 下周X：下一个（或下下周的）周几
  if (!date) {
    const weekMatch = text.match(/(下)?周([一二三四五六日天])/)
    if (weekMatch) {
      const weekdays = { 一: 1, 二: 2, 三: 3, 四: 4, 五: 5, 六: 6, 日: 0, 天: 0 }
      let delta = (weekdays[weekMatch[2]] - new Date().getDay() + 7) % 7
      if (delta === 0) delta = 7
      if (weekMatch[1]) delta += 7
      date = offsetDate(delta)
      text = text.replace(weekMatch[0], " ")
    }
  }

  // 循环：每天/每日、每周/每星期、每月
  if (/每天|每日/.test(text)) {
    recurrence = "daily"
    text = text.replace(/每天|每日/, " ")
  } else if (/每周|每星期/.test(text)) {
    recurrence = "weekly"
    text = text.replace(/每周|每星期/, " ")
  } else if (/每月/.test(text)) {
    recurrence = "monthly"
    text = text.replace(/每月/, " ")
  }

  return { title: text.replace(/\s+/g, " ").trim(), minutes, date, recurrence }
}

function offsetDate(days) {
  const date = new Date()
  date.setDate(date.getDate() + days)
  const two = (value) => String(value).padStart(2, "0")
  return `${date.getFullYear()}-${two(date.getMonth() + 1)}-${two(date.getDate())}`
}

export const RECURRENCE_CN = { daily: "每天", weekly: "每周", monthly: "每月" }
