// Review dates are local calendar labels. UTC keeps day counts independent of DST.
export function reviewDay(day, offset) {
  const date = new Date(day)
  date.setUTCDate(date.getUTCDate() + offset)
  return date.toISOString().slice(0, 10)
}

export function gapTrend(facts, gap) {
  if (facts.comparison_gap) return facts.comparison_gap + '，暂不判断变化。'
  const delta = facts.gap_change
  const change = facts.progress_change
  if (delta == null) {
    if (change == null) return ''
    return change === 0 ? '与上周同日进度相同。'
      : `较上周同日${change > 0 ? '提高' : '下降'} ${Math.abs(change)} 个百分点。`
  }
  if (gap != null && delta !== 0) {
    const before = Math.round((gap - delta) * 10) / 10
    if (gap < 0 && before <= 0) return '与上周同日相比，差距' + (delta > 0 ? '缩小 ' : '扩大 ') + Math.abs(delta) + ' 个百分点。'
    if (gap >= 0 && before < 0) return '已追平上周同日落后的 ' + -before + ' 个百分点。'
    if (gap < 0 && before > 0) return '上周同日领先 ' + before + ' 个百分点，目前已落后。'
  }
  return delta === 0 ? '这周的进度变化与计划一致。'
    : `近 7 天实际进度比计划${delta > 0 ? '多' : '少'}增 ${Math.abs(delta)} 个百分点。`
}

function amount(n) {
  if (n > 0 && n < 0.01) return '不足 0.01'
  return String(Math.round(n * 100) / 100)
}

export function reviewHint({ goal, day, evidence, choices, stagnant }) {
  const { facts, recorded_minutes: effort } = evidence
  if (goal.status === 'paused') return '目标已暂停。恢复后可以安排下一步。'
  if (goal.status === 'done') return '目标已标记完成。可以在下方核对投入与采纳结果。'
  if (goal.progress >= 1) return '进度已达标。可以回看本周投入和采纳结果。'
  const remaining = goal.target - goal.current_value
  if (goal.tracking === 'habit') {
    const done = evidence.examples.some(item => item.day === day)
    const days = 7 - (new Date(day).getUTCDay() || 7) + (done ? 0 : 1)
    const note = done ? '今天已打卡，重复完成不增加天数。' : ''
    const tail = remaining > days ? '按每天最多计一次，本周已无法达标。'
      : remaining === days ? '剩下的每一天都要打卡。' : '按不同日期累计。'
    return `${note}本周还差 ${remaining} 天，还能打卡 ${days} 天。${tail}`
  }
  if (goal.tracking === 'numeric') {
    const unit = ' ' + (goal.unit || '个单位')
    const steps = facts.completed > 0 ? '完成待办后请核对累计值。' : ''
    const rest = `还差 ${amount(remaining)}${unit}。`
    if (!goal.deadline) return rest + steps
    const days = (Date.parse(goal.deadline) - Date.parse(day)) / 86400000 + 1
    if (days < 1) return rest + '已过截止日，请核对进度或调整日期。'
    if (days === 1) return '今天截止，' + rest + steps
    const daily = remaining / days
    return rest + `含今天还剩 ${days} 天，每天${daily < 0.01 ? '' : '约需 '}${amount(daily)}${unit}。` + steps
  }
  const delayed = choices?.existing.find(item => item.postponed > 0)
  if (delayed) return `今天有一步已顺延 ${delayed.postponed} 次。先核对是否能继续，或换成更小的一步。`
  if (effort > 0 && !facts.completed) return '这周记了用时，还没有完成的待办。可以先收尾一项。'
  if (effort > 0 && (stagnant || facts.progress_change === 0)) {
    return '这周有投入，进度与上周同日相同。请核对任务交付情况。'
  }
  if (goal.task_count) return '按子目标计算进度。只关联目标的待办计入投入，完成后不改变任务树进度。'
  if (!goal.direct_total) return '还没有用于计算进度的步骤。先选一件今天能完成的小事。'
  return `已完成 ${goal.direct_done} / ${goal.direct_total} 步。沿用已有待办可以保持总步数不变。`
}
