import React, { useState } from 'react'
import { api } from '../api.js'
import { Icon } from './Icon.jsx'
import { Field } from './Field.jsx'
import { Notice } from './Feedback.jsx'
import { ConfirmModal, MenuItem, MoreMenu, PromptModal } from './Modal.jsx'

// 成长模板选择：预制模板以卡片展示（名称 + 起止称号），自定义卡片展开编辑区。
export function GrowthPicker({ growth, onboarding = false, onSaved, onDismiss }) {
  const [template, setTemplate] = useState(growth.template || 'default')
  const [name, setName] = useState(growth.custom_name || '我的模板')
  const [titles, setTitles] = useState(growth.custom_titles || [])
  const [label, setLabel] = useState(growth.custom_points_label || '')
  const [copyFrom, setCopyFrom] = useState('')
  const [busy, setBusy] = useState(false)
  const [feedback, setFeedback] = useState(null) // { text, error? }

  const presets = growth.presets || []
  const defaultTitles = presets[0]?.titles || []
  const selectedPreset = presets.find((preset) => preset.id === template)
  const previewTitles = template === 'custom'
    ? defaultTitles.map((fallback, index) => titles[index]?.trim() || fallback)
    : selectedPreset?.titles || defaultTitles
  const customInUse = (growth.custom_titles || []).some(Boolean)
  // 「成长值」的叫法跟随所选模板：预设固定（仙侠=法力、西幻=魔力…），自定义可编辑
  const previewLabel = template === 'custom'
    ? (label.trim() || '成长值')
    : selectedPreset?.points_label || growth.points_label || '成长值'

  const save = async (selected = template) => {
    setBusy(true)
    setFeedback(null)
    try {
      const result = await api.put('/api/growth', {
        template: selected,
        ...(selected === 'custom' && {
          custom_name: name,
          custom_titles: defaultTitles.map((_, i) => titles[i] || ''),
          custom_points_label: label.trim().slice(0, 16),
        }),
      })
      onSaved?.(result)
      if (!onboarding) setFeedback({ text: '已保存成长等级模板。' })
    } catch (error) {
      setFeedback({ text: error.message, error: true })
    } finally {
      setBusy(false)
    }
  }

  const copyPreset = () => {
    const preset = presets.find((item) => item.id === copyFrom)
    if (preset) {
      setTitles([...preset.titles])
      setLabel(preset.points_label || '')
      if (!name.trim() || name === '我的模板') setName(`我的${preset.name}模板`)
    }
  }

  return (
    <form className="growth-form" onSubmit={(event) => { event.preventDefault(); save() }}>
      <div className="growth-cards" role="group" aria-label="成长等级模板">
        {presets.map((preset) => (
          <button key={preset.id} type="button" className="growth-card" aria-pressed={template === preset.id}
            disabled={busy} onClick={() => setTemplate(preset.id)}>
            <span className="name"><Icon name="flag" />{preset.name}</span>
            <span className="sample">{preset.titles[0]} → {preset.titles[preset.titles.length - 1]} · {preset.points_label}</span>
          </button>
        ))}
        <button type="button" className="growth-card" aria-pressed={template === 'custom'}
          disabled={busy} onClick={() => setTemplate('custom')}>
          <span className="name"><Icon name="edit" />自定义</span>
          <span className="sample">{customInUse ? `${growth.custom_name}：${previewTitles[0]} → …` : '从空白或复制开始'}</span>
        </button>
      </div>
      <p className="muted">当前预览 <strong>{previewTitles[growth.level - 1]}</strong> · {growth.points.toLocaleString()} {previewLabel}</p>
      {template === 'custom' && (
        <fieldset className="growth-editor" disabled={busy}>
          <legend>编辑称号</legend>
          <div className="growth-editor-tools">
            <Field label="模板名称"><input value={name} maxLength={32} onChange={(event) => setName(event.target.value)} /></Field>
            <Field label="成长值叫法" hint="用来代替「成长值」，留空显示「成长值」">
              <input placeholder="成长值" maxLength={16} value={label} onChange={(event) => setLabel(event.target.value)} />
            </Field>
            <Field label="复制预制模板">
              <select value={copyFrom} onChange={(event) => setCopyFrom(event.target.value)}>
                <option value="">选择模板</option>
                {presets.filter((preset) => preset.id !== 'default').map((preset) => (
                  <option key={preset.id} value={preset.id}>{preset.name}</option>
                ))}
              </select>
            </Field>
            <button type="button" className="ghost" disabled={!copyFrom} onClick={copyPreset}>复制称号</button>
          </div>
          <div className="growth-editor-titles">
            {defaultTitles.map((title, index) => (
              <Field key={title} label={`${title}称号`}>
                <input placeholder={title} maxLength={24} value={titles[index] || ''}
                  onChange={(event) => {
                    const value = event.target.value
                    setTitles((previous) => defaultTitles.map((_, i) => i === index ? value : previous[i] || ''))
                  }} />
              </Field>
            ))}
          </div>
        </fieldset>
      )}
      <details className="growth-preview" open={onboarding || undefined}>
        <summary><Icon name="chevronDown" className="chevron" />查看等级与升级门槛</summary>
        <ul>
          {previewTitles.map((title, index) => (
            <li key={index}><span>{title}</span><small>{growth.thresholds[index].toLocaleString()} {previewLabel}</small></li>
          ))}
        </ul>
      </details>
      <div className="row">
        <button disabled={busy}>{onboarding ? '确认并进入今日' : '保存模板'}</button>
        {onboarding && <button type="button" className="ghost" disabled={busy}
          onClick={() => save('default')}>稍后设置</button>}
        {onboarding && onDismiss && <button type="button" className="text-button" onClick={onDismiss}>本次先不选</button>}
      </div>
      <Notice notice={feedback} />
    </form>
  )
}

export function GrowthSettings({ bare = false }) {
  const [growth, setGrowth] = useState(null)
  const [rewards, setRewards] = useState(null)
  const [achievements, setAchievements] = useState(null)
  const [error, setError] = useState(null) // { text, error? }
  const [rewardOpen, setRewardOpen] = useState(false)
  const [rewardForm, setRewardForm] = useState({ title: '', cost: 100 })
  const [confirm, setConfirm] = useState(null) // { kind: 'redeem' | 'delete', reward }
  const [achOpen, setAchOpen] = useState(false)
  const [achForm, setAchForm] = useState({ title: '', metric: 'actions_done', target: 10 })
  const [confirmAch, setConfirmAch] = useState(null) // 待删除的自定义成就徽章

  const load = () => api.get('/api/growth').then(setGrowth).catch((failure) => setError({ text: failure.message, error: true }))
  const loadRewards = () => api.get('/api/growth/rewards').then(setRewards).catch((failure) => setError({ text: failure.message, error: true }))
  const loadAchievements = () => api.get('/api/growth/achievements').then(setAchievements).catch(() => {})
  React.useEffect(() => { load(); loadRewards(); loadAchievements() }, [])

  const submitReward = async () => {
    await api.post('/api/growth/rewards', {
      title: rewardForm.title.trim(), cost: Math.max(1, Math.round(+rewardForm.cost || 1)),
    })
    setRewardOpen(false)
    await Promise.all([load(), loadRewards()])
    return '已添加愿望。'
  }

  const redeem = async () => {
    const reward = confirm.reward
    setConfirm(null)
    try {
      await api.post(`/api/growth/rewards/${reward.id}/redeem`)
      await Promise.all([load(), loadRewards()])
      setError({ text: `已兑换「${reward.title}」，快去兑现它。` })
    } catch (failure) {
      setError({ text: failure.message, error: true })
    }
  }

  const remove = async () => {
    const reward = confirm.reward
    setConfirm(null)
    try {
      await api.del(`/api/growth/rewards/${reward.id}`)
      await loadRewards()
    } catch (failure) {
      setError({ text: failure.message, error: true })
    }
  }

  const submitAchievement = async () => {
    await api.post('/api/growth/achievements', {
      title: achForm.title.trim(), metric: achForm.metric,
      target: Math.max(1, Math.round(+achForm.target || 1)),
    })
    setAchOpen(false)
    await loadAchievements()
    return '已添加自定义成就。'
  }

  const deleteAchievement = async () => {
    // confirmAch 直接存的就是徽章对象（见 setConfirmAch(badge)）
    const badge = confirmAch
    if (!badge) return
    setConfirmAch(null)
    try {
      await api.del(`/api/growth/achievements/${badge.key.replace('custom-', '')}`)
      await loadAchievements()
      setError({ text: `已删除「${badge.title}」。` })
    } catch (failure) {
      setError({ text: failure.message, error: true })
    }
  }

  // 愿望清单里的「成长值」叫法跟随当前模板（仙侠=法力、西幻=魔力…）
  const pointsLabel = growth?.points_label || '成长值'
  return (
    <section className={`settings-section ${bare ? '' : 'card'}`} id="growth" aria-labelledby="growth-settings-title">
      <div className="section-heading"><h2 id="growth-settings-title">成长等级</h2></div>
      <p className="muted">更换称号模板会保留{pointsLabel}。财富和职场称号仅用于展示进度。</p>
      {growth && <p className="muted">完成一条待办获得 {growth.points_per_action} 点，每天最多 {growth.daily_cap} 点；连续完成还能累积连续天数。</p>}
      <Notice notice={error} />
      {growth && <GrowthPicker growth={growth} onSaved={setGrowth} />}

      <h3 className="sub-heading">成就</h3>
      <div className="achievement-grid">
        {(achievements ?? []).map((badge) => (
          <div key={badge.key} className={`achievement ${badge.achieved ? 'on' : ''}`}>
            <div className="achievement-title">
              <span>{badge.title}</span>
              {badge.custom && <MoreMenu label={`删除成就「${badge.title}」`}>
                <MenuItem danger onClick={() => setConfirmAch(badge)}>删除</MenuItem>
              </MoreMenu>}
            </div>
            <div className="muted">{badge.desc}</div>
            <div className="muted">{badge.achieved ? '已达成' : `${badge.value} / ${badge.target}`}</div>
          </div>
        ))}
        {!achievements && <p className="muted">正在加载成就…</p>}
      </div>
      <div className="row">
        <button type="button" className="ghost" onClick={() => { setAchForm({ title: '', metric: 'actions_done', target: 10 }); setAchOpen(true) }}>
          <Icon name="plus" />自定义成就
        </button>
      </div>

      <PromptModal open={achOpen} title="自定义成就" confirm="添加"
        onSubmit={submitAchievement} onClose={() => setAchOpen(false)}>
        <Field label="名称"><input autoFocus required maxLength={64} value={achForm.title}
          onChange={(event) => setAchForm({ ...achForm, title: event.target.value })} /></Field>
        <Field label="指标">
          <select value={achForm.metric}
            onChange={(event) => setAchForm({ ...achForm, metric: event.target.value })}>
            <option value="actions_done">累计完成待办</option>
            <option value="points">累计{pointsLabel}</option>
            <option value="entries">累计记录</option>
            <option value="notes">知识库笔记</option>
            <option value="streak">最长连续天数</option>
          </select>
        </Field>
        <Field label="目标值" hint="当前值达到目标即点亮">
          <input type="number" min="1" max="999999" value={achForm.target}
            onChange={(event) => setAchForm({ ...achForm, target: event.target.value })} />
        </Field>
      </PromptModal>

      <ConfirmModal open={confirmAch !== null}
        title={confirmAch ? `删除成就「${confirmAch.title}」？` : ''}
        body="只删除这个自定义成就，不影响任何数据。" confirm="删除" danger
        onConfirm={deleteAchievement} onCancel={() => setConfirmAch(null)} />

      <h3 className="sub-heading">愿望清单</h3>
      {rewards && <p className="muted">
        可支配{pointsLabel} <b>{rewards.available}</b>（累计{pointsLabel} − 已兑换，兑换不影响称号等级）。
      </p>}
      {(rewards?.rewards ?? []).map((reward) => (
        <div className="list-item" key={reward.id}>
          <div className="list-copy">
            <div className="row"><b>{reward.title}</b><span className="badge">{reward.cost} {pointsLabel}</span></div>
            {reward.redeemed_count > 0 && <div className="muted">已兑换 {reward.redeemed_count} 次</div>}
          </div>
          {reward.redeemed_count === 0 ? <div className="row">
            <button type="button" className="text-button" disabled={!rewards || rewards.available < reward.cost}
              onClick={() => setConfirm({ kind: 'redeem', reward })}>兑换</button>
            <MoreMenu label={`「${reward.title}」的更多操作`}>
              <MenuItem danger onClick={() => setConfirm({ kind: 'delete', reward })}>删除</MenuItem>
            </MoreMenu>
          </div> : <span className="badge green">已兑换</span>}
        </div>
      ))}
      {rewards && !rewards.rewards.length && <p className="muted">还没有愿望。添加一个奖励，攒够{pointsLabel}就兑现它。</p>}
      <div className="row">
        <button type="button" className="ghost" onClick={() => { setRewardForm({ title: '', cost: 100 }); setRewardOpen(true) }}>
          <Icon name="plus" />添加愿望
        </button>
      </div>

      <PromptModal open={rewardOpen} title="添加愿望" confirm="添加"
        onSubmit={submitReward} onClose={() => setRewardOpen(false)}>
        <Field label="愿望"><input autoFocus required maxLength={128} value={rewardForm.title}
          onChange={(event) => setRewardForm({ ...rewardForm, title: event.target.value })} /></Field>
        <Field label={`所需${pointsLabel}`} hint="完成待办攒到这个数就能兑换">
          <input type="number" min="1" max="999999" value={rewardForm.cost}
            onChange={(event) => setRewardForm({ ...rewardForm, cost: event.target.value })} />
        </Field>
      </PromptModal>

      <ConfirmModal
        open={confirm?.kind === 'redeem'}
        title={confirm ? `兑换「${confirm.reward.title}」？` : ''}
        body={confirm ? `将消耗 ${confirm.reward.cost} 可支配${pointsLabel}。` : ''}
        confirm="兑换"
        onConfirm={redeem}
        onCancel={() => setConfirm(null)} />
      <ConfirmModal
        open={confirm?.kind === 'delete'}
        title={confirm ? `删除「${confirm.reward.title}」？` : ''}
        confirm="删除" danger
        onConfirm={remove}
        onCancel={() => setConfirm(null)} />
    </section>
  )
}
