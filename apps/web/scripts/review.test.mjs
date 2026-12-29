import test from 'node:test'
import assert from 'node:assert/strict'
import { reviewDay, reviewHint, gapTrend } from '../src/lib/reviewGuide.js'

function hint(tracking, fields, overrides = {}) {
  return reviewHint({
    goal: { tracking, progress: 0.4, status: 'active', ...fields },
    day: '2026-12-29', evidence: { facts: { completed: 0 }, examples: [] }, ...overrides,
  })
}

test('decision dates stay on local calendar labels across leap day, DST and year end', () => {
  assert.equal(reviewDay('2024-02-24', 7), '2024-03-02')
  assert.equal(reviewDay('2026-03-07', 7), '2026-03-14')
  assert.equal(reviewDay('2026-10-31', 7), '2026-11-07')
  assert.equal(reviewDay('2026-12-29', 7), '2027-01-05')
})

test('numeric pace includes today, has no fictional deadline and handles small remainders', () => {
  const goal = { target: 60, current_value: 24, unit: '页' }
  assert.match(hint('numeric', { ...goal, deadline: '2027-01-07' }), /还剩 10 天，每天约需 3.6 页/)
  assert.doesNotMatch(hint('numeric', goal), /每天|截止/)
  assert.match(hint('numeric', { ...goal, deadline: '2026-12-29' }), /今天截止/)
  assert.match(hint('numeric', { ...goal, deadline: '2026-12-27' }), /已过截止日/)
  assert.match(hint('numeric', { ...goal, current_value: 59.999 }), /不足 0.01/)
})

test('habit guidance counts remaining distinct days, including unfilled Sunday only once', () => {
  const day = '2027-01-03'
  const goal = { target: 5, current_value: 4 }
  assert.match(hint('habit', goal, { day }), /还能打卡 1 天/)
  assert.match(hint('habit', goal, { day, evidence: { facts: {}, examples: [{ day }] } }),
    /今天已打卡.*还能打卡 0 天.*无法达标/)
  assert.match(hint('habit', { target: 7, current_value: 0 }, { day: '2027-01-04' }), /还能打卡 7 天/)
})

test('missing comparisons stay distinct from flat progress and widening gaps', () => {
  assert.match(gapTrend({ comparison_gap: '缺少上周同日快照' }, -20), /暂不判断/)
  assert.match(gapTrend({ progress_change: 0 }), /进度相同/)
  assert.match(gapTrend({ gap_change: -2 }, -20), /扩大 2/)
  assert.match(gapTrend({ gap_change: 4 }, -20), /缩小 4/)
  assert.match(gapTrend({ gap_change: 10.1 }, 0.1), /追平.* 10 /)
  assert.match(hint('plan', { task_count: 1 }, {
    evidence: { recorded_minutes: 52, facts: { completed: 0 } },
  }), /还没有完成的待办/)
  assert.match(hint('plan', {}, { choices: { existing: [{ postponed: 3 }] } }), /顺延 3 次/)
})
