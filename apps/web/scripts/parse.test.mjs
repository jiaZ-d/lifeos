import test from 'node:test'
import assert from 'node:assert/strict'
import { formatDateCN, formatRange } from '../src/lib/format.js'
import { parseQuickInput, parseRecord } from '../src/lib/parse.js'

const parse = input => parseQuickInput(input, new Date(2026, 11, 30, 23, 57))

test('relative days and next calendar week cross a year', () => {
  assert.equal(parse('大后天 复盘').date, '2027-01-02')
  assert.equal(parse('大后天 复盘').title, '复盘')
  assert.equal(parse('下周五去公园').date, '2027-01-08')
  assert.equal(parse('下周一 写总结').date, '2027-01-04')
  assert.equal(parse('下周三 开会').date, '2027-01-06')
  assert.equal(parse('周日 走路').date, '2027-01-03')
  assert.equal(parse('本周一 写总结').date, '2026-12-28')
  assert.equal(parse('本周三 写总结').date, '2026-12-30')
})

test('recurring weekday is kept together', () => {
  assert.deepEqual(parse('每周五 慢跑半小时'), {
    title: '慢跑', date: '2027-01-01', minutes: 30, recurrence: 'weekly',
  })
  assert.deepEqual(parse('每周五半小时 运动'), {
    title: '运动', date: '2027-01-01', minutes: 30, recurrence: 'weekly',
  })
  assert.equal(parse('每星期天 打扫').recurrence, 'weekly')
  assert.deepEqual(parse('明天 阅读 45分钟 每天'), {
    title: '阅读', date: '2026-12-31', minutes: 45, recurrence: 'daily',
  })
})

test('Chinese durations, decimal hours and overlong estimates stay visible', () => {
  for (const [phrase, expected] of [['一个半小时', 90], ['1小时30分钟', 90], ['1.5小时', 90],
    ['1 小时 30 分钟', 90], ['45 分钟', 45], ['两小时', 120], ['三十五分钟', 35], ['十分钟', 10], ['半个小时', 30], ['5小时', 300]]) {
    const item = parse('完成报告' + phrase)
    assert.equal(item.minutes, expected, phrase)
    assert.equal(item.title, '完成报告')
  }
})

test('quick record preserves the original wording', () => {
  assert.deepEqual(parseRecord('慢跑 3 公里 半小时'), {
    category: 'exercise', content: '慢跑 3 公里 半小时', minutes: 30,
  })
  assert.equal(parseRecord('阅读一小时').category, 'study')
  assert.equal(parseRecord('睡觉 8小时').minutes, 480)
})

test('calendar labels use civil dates even across timezones, leap years and early years', () => {
  assert.equal(formatDateCN('0001-01-01'), '1 月 1 日 周一')
  assert.equal(formatDateCN('2024-02-29T23:10:00-07:00'), '2 月 29 日 周四')
  assert.equal(formatRange('0099-12-01', '0100-01-01'), '0099-12-01 ~ 0099-12-31')
  assert.equal(formatRange('0001-01-01', '0001-01-02'), '0001-01-01')
  assert.equal(formatRange('2024-02-01', '2024-03-01'), '2024-02-01 ~ 2024-02-29')
  assert.equal(formatRange('2023-02-01', 'bad date'), '2023-02-01')
})
