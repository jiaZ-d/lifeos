// 各分类专属字段：key -> [中文名, 输入类型]
export const CATEGORY_FIELDS = {
  work: { minutes: ['耗时（分钟）', 'number'] },
  routine: { sleep_hours: ['睡眠（小时）', 'number'] },
  diet: { meal: ['餐次', 'text'], health: ['健康度（1-5）', 'number'] },
  study: { minutes: ['学习（分钟）', 'number'], subject: ['主题', 'text'] },
  exercise: { type: ['运动类型', 'text'], minutes: ['时长（分钟）', 'number'], intensity: ['强度', 'text'] },
  social: { occasion: ['场合', 'text'] },
}

const known = category => typeof category === 'string' && Object.hasOwn(CATEGORY_FIELDS, category)
const categories = list => Array.isArray(list) && list.length > 0 && list.every(known)
const plain = value => value != null && typeof value === 'object' && !Array.isArray(value)

export function isRecordDraft(data) {
  const form = data?.form
  if (!plain(form) || !known(data.cat) || data.isPrivate || data.is_private ||
      form.is_private || data.editing?.is_private || data.pin || form.pin || data.file) return false
  if (data.editing && (!Number.isSafeInteger(data.editing.id) || !categories(data.editing.categories))) return false
  if (data.copyCategories && !categories(data.copyCategories)) return false
  if (data.extras && (!plain(data.extras) || !Object.values(data.extras).every(plain))) return false
  return [form.title, form.content, form.tags].every(text => text == null || typeof text === 'string')
}

export const recordPreview = data => isRecordDraft(data) && (data.form.title || data.form.content || '无标题记录')
