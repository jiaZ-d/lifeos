import React, { useEffect, useRef, useState } from 'react'
import './Settings.css'
import { useLocation, useOutletContext } from 'react-router-dom'
import { api } from '../api.js'
import { Page } from '../components/Page.jsx'
import { ConfirmModal } from '../components/Modal.jsx'
import { Icon } from '../components/Icon.jsx'
import { Check, Field } from '../components/Field.jsx'
import { Loading, Notice } from '../components/Feedback.jsx'
import { Segmented } from '../components/Segmented.jsx'
import RestoreProgress, { fileSize, RestoreSpace } from '../components/RestoreProgress.jsx'
import RecoveryCheck from '../components/RecoveryCheck.jsx'
import { GrowthSettings } from '../components/GrowthPicker.jsx'
import { CATEGORIES } from '../lib/format.js'

const SECTIONS = [['growth', '成长等级'], ['security', 'PIN 与加密'], ['privacy', '分类隐私'], ['ai', 'AI 配置'], ['tokens', 'API 令牌'], ['backup', '数据备份']]
const SECTION_ICONS = { growth: 'flag', security: 'lock', privacy: 'eye', ai: 'sparkle', tokens: 'lock', backup: 'download' }
const AUDIT_CN = { ok: '成功', denied: '未授权', error: '失败' }
const AUDIT_FILTERS = [['all', '全部'], ['ok', '成功'], ['denied', '未授权'], ['error', '失败']]
const AUDIT_PAGE = 50 // 审计日志每页条数，与接口默认值一致
const THINKING_CN = { default: '默认', off: '关闭', low: '低', medium: '中', high: '高' }

function Section({ id, title, desc, children }) {
  return (
    <section className="settings-section" id={id} aria-labelledby={`${id}-title`}>
      <div className="section-heading"><h2 id={`${id}-title`}>{title}</h2></div>
      {desc && <p className="muted">{desc}</p>}
      {children}
    </section>
  )
}

export default function Settings() {
  const location = useLocation()
  // 左侧列表即页签：点哪个分区只显示哪个分区；/settings#growth 这类链接自动切换
  const [tab, setTab] = useState(() => {
    const hash = location.hash.replace('#', '')
    return SECTIONS.some(([id]) => id === hash) ? hash : 'growth'
  })
  useEffect(() => {
    const hash = location.hash.replace('#', '')
    if (SECTIONS.some(([id]) => id === hash)) setTab(hash)
  }, [location.hash])

  const selectTab = (id) => {
    setTab(id)
    window.history.replaceState(null, '', `#${id}`)
  }

  const [privacy, setPrivacy] = useState(null)
  const [pin, setPin] = useState({ old: '', new1: '', new2: '' })
  const [recovery, setRecovery] = useState('')
  const [pinStatus, setPinStatus] = useState(null)
  const [pinMsg, setPinMsg] = useState(null) // { text, error? }
  const [privacyMsg, setPrivacyMsg] = useState(null)
  const [apiKey, setApiKey] = useState('')
  const [keyMasked, setKeyMasked] = useState('')
  const [hasApiKey, setHasApiKey] = useState(false)
  const [keyRevealed, setKeyRevealed] = useState(false)
  const [llmCfg, setLlmCfg] = useState(null)
  const [refreshingModels, setRefreshingModels] = useState(false)
  const [savingKey, setSavingKey] = useState(false)
  const [models, setModels] = useState([])
  const [modelSource, setModelSource] = useState('preset')
  const [customModel, setCustomModel] = useState(false)
  const [llmMsg, setLlmMsg] = useState(null) // { text, error? }
  const { is_admin: isAdmin } = useOutletContext()
  const selectedSection = useRef(null)
  const [loadError, setLoadError] = useState(null)
  const [retry, setRetry] = useState(0)
  const waiting = (tab === 'security' && !pinStatus) || (tab === 'privacy' && !privacy) || (tab === 'ai' && !llmCfg)
  const backupInput = useRef(null)
  const [backupBusy, setBackupBusy] = useState(false)
  const [backupNotice, setBackupNotice] = useState(null) // { text, error?, download? }
  const [restoring, setRestoring] = useState(false)
  const [restore, setRestore] = useState(null)
  const [backupCfg, setBackupCfg] = useState(null)
  const [growthRevision, setGrowthRevision] = useState(0)
  const [confirm, setConfirm] = useState(null)
  // API 令牌与 MCP 审计（进入页签时加载）
  const [tokens, setTokens] = useState(null)
  const [auditLogs, setAuditLogs] = useState(null)
  const [auditFilter, setAuditFilter] = useState('all') // all | ok | denied | error
  const [auditHasMore, setAuditHasMore] = useState(false) // 当前筛选下是否还有更早的记录
  const [tokenName, setTokenName] = useState('')
  const [newToken, setNewToken] = useState(null) // { token, name } 明文只展示一次
  const [revokeTarget, setRevokeTarget] = useState(null)
  const [tokensBusy, setTokensBusy] = useState(false)
  const [tokensMsg, setTokensMsg] = useState(null) // { text, error? }

  const load = async (signal) => {
    const read = async (url, apply) => {
      const data = await api.get(url, { signal })
      if (!signal?.aborted) apply(data)
    }
    if (tab === 'privacy') return read('/api/entries/privacy', setPrivacy)
    if (tab === 'security') return read('/api/auth/pin/status', setPinStatus)
    if (tab === 'backup' && isAdmin) return read('/api/stats/backup-settings', setBackupCfg)
    if (tab !== 'ai') return
    // Editing local options should never wait for the provider's /models endpoint.
    return read('/api/llm/config', cfg => {
      setLlmCfg({ base_url: cfg.base_url, model: cfg.model, thinking: cfg.thinking || 'default' })
      setKeyMasked(cfg.api_key_masked || '')
      setHasApiKey(!!cfg.has_api_key)
      if (!llmCfg) {
        setModels(cfg.preset_models || [])
        setCustomModel(Boolean(cfg.model && !cfg.preset_models?.includes(cfg.model)))
      }
    })
  }
  useEffect(() => {
    const item = selectedSection.current
    if (item) {
      const strip = item.parentElement
      if (strip.scrollWidth > strip.clientWidth) {
        const left = item.getBoundingClientRect().left - strip.getBoundingClientRect().left
        strip.scrollLeft += left - (strip.clientWidth - item.offsetWidth) / 2
      }
    }
    if (tab === 'ai' && llmCfg) return
    const notify = { security: setPinMsg, privacy: setPrivacyMsg, ai: setLlmMsg, backup: setBackupNotice }[tab]
    if (!notify) return
    const request = new AbortController()
    setLoadError(null)
    load(request.signal).catch(error => {
      if (request.signal.aborted) return
      const notice = { text: '设置加载失败，' + error.message, error: true }
      if (waiting) setLoadError({ ...notice, tab })
      else notify(notice)
    })
    return () => request.abort()
  }, [tab, retry])

  const fetchAudit = (status = auditFilter, beforeId = null) => api.get(
    `/api/tokens/audit?limit=${AUDIT_PAGE}${status !== 'all' ? `&status=${status}` : ''}${beforeId ? `&before_id=${beforeId}` : ''}`)

  const loadTokens = async () => {
    const [list, audit] = await Promise.all([api.get('/api/tokens'), fetchAudit()])
    setTokens(list)
    setAuditLogs(audit)
    setAuditHasMore(audit.length === AUDIT_PAGE)
  }
  useEffect(() => {
    if (tab === 'tokens') loadTokens().catch((error) => setTokensMsg({ text: error.message, error: true }))
  }, [tab])

  // 切换结果筛选：从第一页重新取
  const changeAuditFilter = (value) => {
    setAuditFilter(value)
    setAuditLogs(null)
    setAuditHasMore(false)
    fetchAudit(value)
      .then((rows) => { setAuditLogs(rows); setAuditHasMore(rows.length === AUDIT_PAGE) })
      .catch((error) => setTokensMsg({ text: error.message, error: true }))
  }

  // 追加更早的一页（游标是当前最后一条的 id）
  const loadMoreAudit = async () => {
    if (!auditLogs?.length) return
    setTokensBusy(true)
    try {
      const more = await fetchAudit(auditFilter, auditLogs[auditLogs.length - 1].id)
      setAuditLogs((prev) => [...prev, ...more])
      setAuditHasMore(more.length === AUDIT_PAGE)
    } catch (error) {
      setTokensMsg({ text: error.message, error: true })
    } finally {
      setTokensBusy(false)
    }
  }

  const createToken = async () => {
    setTokensBusy(true)
    setTokensMsg(null)
    try {
      const created = await api.post('/api/tokens', { name: tokenName.trim() || '未命名令牌' })
      setNewToken(created)
      setTokenName('')
      // 本地立即插入，后台再对账；即使对账失败列表也已更新
      setTokens((prev) => [{
        id: created.id, name: created.name, prefix: created.prefix,
        created_at: created.created_at, last_used_at: null, revoked: false,
      }, ...(prev ?? [])])
      try { await loadTokens() } catch { /* 已用本地状态展示 */ }
    } catch (error) {
      setTokensMsg({ text: error.message, error: true })
    } finally {
      setTokensBusy(false)
    }
  }

  const revokeToken = async () => {
    const target = revokeTarget
    setRevokeTarget(null)
    if (!target) return
    setTokensBusy(true)
    try {
      const result = await api.del(`/api/tokens/${target.id}`)
      // 本地立即更新（吊销=标记已吊销，删除=移除记录），后台再对账
      if (result?.deleted) setTokens((prev) => (prev ?? []).filter((item) => item.id !== target.id))
      else setTokens((prev) => (prev ?? []).map((item) => item.id === target.id ? { ...item, revoked: true } : item))
      setNewToken(null)
      try { await loadTokens() } catch { /* 已用本地状态展示 */ }
      setTokensMsg(result?.deleted
        ? { text: `已删除「${target.name}」的令牌记录，审计日志不受影响。` }
        : { text: `已吊销「${target.name}」，使用该令牌的客户端立即失效。` })
    } catch (error) {
      setTokensMsg({ text: error.message, error: true })
    } finally {
      setTokensBusy(false)
    }
  }

  const setupPin = async () => {
    if (pin.new1 !== pin.new2) return setPinMsg({ text: '两次新 PIN 不一致', error: true })
    if (pin.new1.length < 6) return setPinMsg({ text: 'PIN 至少 6 位', error: true })
    try {
      if (pinStatus.exists) {
        if (!pin.old) return setPinMsg({ text: '请输入当前 PIN', error: true })
        await api.put('/api/auth/pin', { old_pin: pin.old, new_pin: pin.new1 })
      } else {
        await api.post('/api/auth/pin/setup', { pin: pin.new1 })
      }
      if (recovery) {
        await api.post('/api/auth/pin/recovery-wrap', { pin: pin.new1, recovery_passphrase: recovery })
        setPinMsg({ text: 'PIN 已保存，且已启用管理员恢复（请记好恢复口令）' })
      } else {
        setPinMsg({ text: 'PIN 已保存' })
      }
      setPin({ old: '', new1: '', new2: '' })
      setRecovery('')
      await load()
    } catch (ex) {
      setPinMsg({ text: ex.message, error: true })
    }
  }

  const setPrivacyOpt = async (category, field, value) => {
    try {
      await api.put('/api/entries/privacy', { category, [field]: value })
      await load()
      setPrivacyMsg({ text: '隐私设置已保存。' })
    } catch (ex) {
      setPrivacyMsg({ text: ex.message, error: true })
    }
  }

  const revealKey = async () => {
    if (keyRevealed) { setKeyRevealed(false); setApiKey(''); return }
    try {
      const r = await api.get('/api/llm/config/reveal')
      setApiKey(r.api_key)
      setKeyRevealed(true)
    } catch (ex) {
      setLlmMsg({ text: ex.message, error: true })
    }
  }

  const saveKey = async () => {
    if (!llmCfg || savingKey) return
    setSavingKey(true)
    try {
      await api.put('/api/llm/config', {
        api_key: apiKey || null,
        base_url: llmCfg.base_url || null,
        model: llmCfg.model || null,
        thinking: llmCfg.thinking || 'default',
      })
      setLlmMsg({ text: 'LLM 配置已保存（持久化到本机 config/llm_config.json）' })
      setApiKey('')
      setKeyRevealed(false)
      await load()
    } catch (ex) {
      setLlmMsg({ text: ex.message, error: true })
    } finally {
      setSavingKey(false)
    }
  }

  const testLlm = async () => {
    setLlmMsg({ text: '连通性测试中…' })
    try {
      const r = await api.post('/api/llm/test')
      setLlmMsg(r.ok ? { text: '连接成功，AI 服务可用' } : { text: `连接失败：${r.error}`, error: true })
    } catch (error) {
      setLlmMsg({ text: error.message, error: true })
    }
  }

  const reloadModels = async () => {
    if (refreshingModels) return
    setRefreshingModels(true)
    setLlmMsg({ text: '获取模型列表中…' })
    try {
      const m = await api.get('/api/llm/models')
      setModels(m.models || [])
      setModelSource(m.source || 'preset')
      setLlmMsg({ text: m.source === 'provider' ? `已从服务商获取 ${m.models.length} 个模型` : '使用预设模型列表（未配置 Key 或服务商不支持列表接口）' })
    } catch (ex) {
      setLlmMsg({ text: ex.message, error: true })
    } finally {
      setRefreshingModels(false)
    }
  }

  const exportData = async () => {
    setBackupBusy(true)
    setBackupNotice(null)
    try {
      const result = await api.post('/api/stats/export')
      const url = `/api/stats/backups/${encodeURIComponent(result.file)}`
      const download = document.createElement('a')
      download.href = url
      download.download = result.file
      download.click()
      setBackupNotice({ text: `已生成备份 ${result.file}`, download: url })
    } catch (error) {
      setBackupNotice({ text: error.message, error: true })
    } finally {
      setBackupBusy(false)
    }
  }

  const saveBackupCfg = async (auto_enabled) => {
    setBackupBusy(true)
    try {
      setBackupCfg(await api.put('/api/stats/backup-settings', { auto_enabled }))
      setBackupNotice({ text: '备份设置已保存。' })
    } catch (error) {
      setBackupNotice({ text: error.message, error: true })
    } finally {
      setBackupBusy(false)
    }
  }

  const verifyBackup = async (account) => {
    setBackupBusy(true)
    setBackupNotice(null)
    try {
      const result = await api.post('/api/stats/backup-verify/' + account.user_id)
      setBackupNotice({ text: result.ok ? `${account.username} 的恢复演练通过。` : result.error, error: !result.ok })
      setBackupCfg(await api.get('/api/stats/backup-settings'))
    } catch (error) {
      setBackupNotice({ text: error.message, error: true })
    } finally {
      setBackupBusy(false)
    }
  }

  const backupNow = async () => {
    setBackupBusy(true)
    setBackupNotice(null)
    try {
      const result = await api.post('/api/stats/backup-now')
      const messages = [`已在本地备份 ${result.files.length} 个账户。`]
      if (result.errors?.length) messages.push(`另有 ${result.errors.length} 个账户备份失败，请检查附件与服务日志。`)
      setBackupNotice({ text: messages.join(' '), error: Boolean(result.errors?.length) })
      setBackupCfg(await api.get('/api/stats/backup-settings'))
    } catch (error) {
      setBackupNotice({ text: error.message, error: true })
    } finally {
      setBackupBusy(false)
    }
  }

  const selectBackup = async (event) => {
    const file = event.target.files[0]
    event.target.value = ''
    if (file) await inspectBackup(file)
  }

  const inspectBackup = async (file) => {
    if (file.size > 256 * 1024 * 1024) {
      setRestore(null)
      setBackupNotice({ text: '备份不能超过 256 MiB。', error: true })
      return
    }
    setBackupBusy(true)
    setBackupNotice(null)
    setRestore(null)
    try {
      const preview = await api.putFile('/api/stats/import/preview', file)
      setRestore({ file, preview })
    } catch (error) {
      setBackupNotice({ text: error.message, error: true })
    } finally {
      setBackupBusy(false)
    }
  }

  const importData = async () => {
    if (!restore || restore.stale || restore.preview.space.state === 'short') return
    setBackupBusy(true)
    setBackupNotice(null)
    try {
      const mode = restore.preview.version ? 'restore' : 'skip'
      setRestoring(mode === 'restore')
      const result = await api.putFile(`/api/stats/import?conflict=${mode}`, restore.file, restore.preview.digest)
      setBackupNotice({ text: mode === 'restore'
        ? `恢复完成。已恢复 ${result.counts.entries || 0} 条记录、${result.counts.knowledge_notes || 0} 篇笔记、${result.files} 个文件。`
        : `已导入 ${result.imported} 条公开记录，跳过 ${result.skipped} 条。` })
      setRestore(null)
      if (mode === 'restore') setGrowthRevision((version) => version + 1)
      // A later refresh failure cannot undo or invalidate the successful restore.
      if (isAdmin) load().catch(() => setBackupNotice(prev => ({
        text: (prev?.text || '已恢复。') + ' 备份列表刷新失败，请稍后重新打开。'
      })))
    } catch (error) {
      if (error.status === 507) setRestore(current => current && { ...current, stale: true })
      setBackupNotice({ text: error.message, error: true })
    } finally {
      setRestoring(false)
      setBackupBusy(false)
    }
  }

  return (
    <Page title="设置" desc="成长称号、隐私与加密、AI 配置和数据备份都在这里。">
      <div className="settings-layout">
        <nav className="settings-nav" aria-label="设置分区">
          {SECTIONS.map(([id, name]) => (
            <button key={id} ref={tab === id ? selectedSection : null} type="button" className={tab === id ? 'active' : ''}
              aria-current={tab === id ? 'page' : undefined}
              onClick={() => selectTab(id)}>
              <Icon name={SECTION_ICONS[id]} />{name}
            </button>
          ))}
        </nav>

        <div className="settings-pane">
          {waiting && (loadError?.tab === tab
            ? <Notice notice={loadError}>
                <button type="button" className="text-button" onClick={() => setRetry(n => n + 1)}>重新加载设置</button>
              </Notice>
            : <Loading label="正在加载设置…" />)}
          {tab === 'growth' && <GrowthSettings key={growthRevision} bare />}

          {tab === 'security' && !waiting && <Section id="security" title="PIN 与私密数据加密">
            <p className="muted">
              {pinStatus.exists
                ? 'PIN 已设置。修改需输入当前 PIN；私密数据在改 PIN 后依然可解密。'
                : 'PIN 用于加密私密记录。'}
              {pinStatus.recovery_enabled
                ? ' 管理员恢复已启用：忘记 PIN 可联系管理员找回。'
                : ' 请牢记 PIN：未启用管理员恢复时，忘记将无法解密私密记录。'}
            </p>
            <div className="field-grid">
              {pinStatus.exists && (
                <Field label="当前 PIN"><input type="password" autoComplete="current-password" value={pin.old}
                  onChange={(e) => setPin({ ...pin, old: e.target.value })} /></Field>
              )}
              <Field label={pinStatus.exists ? '新 PIN' : '设置 PIN'} hint="至少 6 位">
                <input type="password" autoComplete="new-password" value={pin.new1}
                  onChange={(e) => setPin({ ...pin, new1: e.target.value })} /></Field>
              <Field label="确认新 PIN"><input type="password" autoComplete="new-password" value={pin.new2}
                onChange={(e) => setPin({ ...pin, new2: e.target.value })} /></Field>
            </div>
            <div className="row">
              <button type="button" onClick={setupPin}>保存 PIN</button>
              {pinStatus.recovery_enabled && <span className="badge green">管理员恢复已启用</span>}
            </div>
            {isAdmin && <div className="panel-soft">
              <b>管理员恢复</b>
              {pinStatus.recovery_enabled ? <>
                <p className="muted">已启用：忘记 PIN 时，可凭恢复口令为任何账户设置新 PIN。</p>
                <div className="row">
                  <button type="button" className="text-button destructive" onClick={() => setConfirm({
                    title: '确认退出管理员恢复？',
                    body: '退出后忘记 PIN 将无法找回私密数据。',
                    confirm: '退出恢复', danger: true,
                    action: async () => {
                      await api.del('/api/auth/pin/recovery-wrap')
                      setPinMsg({ text: '已退出管理员恢复（恢复包装已删除）' })
                      await load()
                    },
                  })}>关闭管理员恢复</button>
                </div>
              </> : <>
                <p className="muted">填写恢复口令并保存 PIN 即启用。启用后可帮助任何账户找回忘记的 PIN。</p>
                <Field label="恢复口令" hint="至少 8 位，仅管理员可见">
                  <input type="password" autoComplete="new-password" className="recovery-input"
                    value={recovery} onChange={(e) => setRecovery(e.target.value)} /></Field>
              </>}
            </div>}
            <Notice notice={pinMsg} />
          </Section>}

          {tab === 'privacy' && !waiting && <Section id="privacy" title="分类隐私与 AI 参与范围"
            desc="未勾选「AI 可用」的分类不会进入任何 LLM 推演或总结（与单条记录的授权取交集）。">
            {CATEGORIES.map(([k, label]) => {
              const p = privacy.find((x) => x.category === k) || {}
              return (
                <div className="list-item" key={k}>
                  <span>{label}</span>
                  <div className="row">
                    <Check label="AI 可用" checked={p.ai_allowed ?? (k !== 'social')}
                      onChange={(e) => setPrivacyOpt(k, 'ai_allowed', e.target.checked)} />
                    <Check label="可见" checked={p.visible ?? true}
                      onChange={(e) => setPrivacyOpt(k, 'visible', e.target.checked)} />
                    <Check label="需 PIN" checked={p.pin_required ?? false}
                      onChange={(e) => setPrivacyOpt(k, 'pin_required', e.target.checked)} />
                  </div>
                </div>
              )
            })}
            <Notice notice={privacyMsg} />
          </Section>}

          {tab === 'ai' && !waiting && <Section id="ai" title="AI 配置（默认智谱 GLM）">
            {isAdmin ? (
              <>
                <p className="muted">如使用外部模型，调用时会向该端点发送相关输入。本机备份和下周计划不调用模型。配置保存在本机 <code>config/llm_config.json</code>。保存配置后，可以点「刷新模型」向服务商获取可用模型。</p>
                <div className="field-grid">
                  <Field label="API Key" className="wide">
                    <div className="field-controls">
                      {keyMasked && !apiKey ? <>
                        <input value={keyMasked} readOnly type="password" className="readonly" aria-label="API Key（已隐藏）" />
                        <button type="button" className="ghost" onClick={revealKey}>查看</button>
                      </> : <>
                        <input placeholder={keyMasked ? '输入新 API Key，留空保持不变' : '粘贴 API Key'} value={apiKey}
                          type={keyRevealed ? 'text' : 'password'} autoComplete="off" aria-label="API Key"
                          onChange={(e) => setApiKey(e.target.value)} />
                        {apiKey && <button type="button" className="ghost" onClick={() => { setApiKey(''); setKeyRevealed(false) }}>清空</button>}
                      </>}
                    </div>
                  </Field>
                  <Field label="端点 URL" className="wide">
                    <div className="field-controls">
                      <input placeholder="https://open.bigmodel.cn/api/paas/v4" value={llmCfg.base_url}
                        onChange={(e) => setLlmCfg({ ...llmCfg, base_url: e.target.value })} />
                      <button type="button" className="ghost" disabled={refreshingModels || savingKey} onClick={reloadModels} title="从服务商刷新可选模型列表">刷新模型</button>
                    </div>
                  </Field>
                  {!customModel ? (
                    <Field label="模型" hint={modelSource === 'provider' ? '来自服务商实时列表' : '预设列表'} className="wide">
                      <div className="field-controls">
                        <select value={llmCfg.model}
                          onChange={(e) => {
                            if (e.target.value === '__custom__') { setCustomModel(true); return }
                            setLlmCfg({ ...llmCfg, model: e.target.value })
                          }}>
                          {!models.includes(llmCfg.model) && <option value={llmCfg.model}>{llmCfg.model || '选择模型'}</option>}
                          {models.map((m) => <option key={m} value={m}>{m}</option>)}
                          <option value="__custom__">自定义模型…</option>
                        </select>
                      </div>
                    </Field>
                  ) : (
                    <Field label="模型代码" className="wide">
                      <div className="field-controls">
                        <input placeholder="如 glm-5.3-flash" value={llmCfg.model}
                          onChange={(e) => setLlmCfg({ ...llmCfg, model: e.target.value })} />
                        <button type="button" className="ghost" onClick={() => setCustomModel(false)}>改用列表选择</button>
                      </div>
                    </Field>
                  )}
                  <Field label="思考强度">
                    <select value={llmCfg.thinking || 'default'}
                      onChange={(e) => setLlmCfg({ ...llmCfg, thinking: e.target.value })}>
                      <option value="default">默认（跟随服务商）</option>
                      <option value="off">关闭（响应最快）</option>
                      <option value="low">低</option>
                      <option value="medium">中</option>
                      <option value="high">高（更强推理）</option>
                    </select>
                  </Field>
                </div>
                <div className="row">
                  <button type="button" onClick={saveKey} disabled={savingKey}>{savingKey ? '正在保存…' : '保存配置'}</button>
                  <button type="button" className="ghost" onClick={testLlm}>测试连接</button>
                </div>
                <p className="muted toolbar-hint">
                  {hasApiKey ? <>已配置 API Key · 模型：{llmCfg.model}</> : <>未配置 API Key · AI 功能将使用内置模板</>}
                </p>
              </>
            ) : (
              <>
                <p className="muted">
                  当前端点：{llmCfg.base_url} · 模型：{llmCfg.model}
                  {keyMasked ? ` · API Key：${keyMasked}` : ' · 未配置 API Key'}
                  · 思考强度：{THINKING_CN[llmCfg.thinking || 'default']}
                </p>
                <p className="muted">修改 LLM 配置请联系管理员。</p>
              </>
            )}
            <Notice notice={llmMsg} />
          </Section>}

          {tab === 'tokens' && <Section id="tokens" title="API 令牌与审计"
            desc="为 MCP 等外部工具生成集成令牌（明文只在生成时显示一次，服务端只存哈希）；MCP 的每次工具调用都会记录审计日志，未授权尝试也会被记录。">
            <Notice notice={tokensMsg} />
            <div className="field-grid">
              <Field label="令牌名称" hint="用于区分用途，如 Claude Desktop、Cursor" className="wide">
                <input value={tokenName} maxLength={64} placeholder="用途名称" autoComplete="off"
                  onChange={(event) => setTokenName(event.target.value)} />
              </Field>
            </div>
            <div className="row">
              <button type="button" onClick={createToken} disabled={tokensBusy}><Icon name="plus" />生成令牌</button>
            </div>
            {newToken && <div className="panel-soft">
              <b>令牌已生成，请立即复制保存（关闭后将无法再次查看）</b>
              <code className="token-plain">{newToken.token}</code>
              <p className="muted">在 MCP 客户端中作为 Authorization: Bearer 请求头使用。</p>
              <div className="row">
                <button type="button" className="ghost" disabled={tokensBusy}
                  onClick={() => navigator.clipboard?.writeText(newToken.token)
                    .then(() => setTokensMsg({ text: '已复制到剪贴板。' }))
                    .catch(() => setTokensMsg({ text: '复制失败，请手动选中复制。', error: true }))}>复制令牌</button>
                <button type="button" className="text-button" onClick={() => setNewToken(null)} disabled={tokensBusy}>我已保存</button>
              </div>
            </div>}
            <h3 className="sub-heading">已生成的令牌</h3>
            <div className="sub-panel">
              {tokens?.map((item) => (
                <div className="list-item" key={item.id}>
                  <div className="list-copy">
                    <div className="row">
                      <b>{item.name}</b>
                      <span className="badge">{item.prefix}…</span>
                      {item.revoked && <span className="badge red">已吊销</span>}
                    </div>
                    <div className="muted">
                      创建于 {item.created_at.slice(0, 19).replace('T', ' ')}
                      {item.last_used_at ? ` · 最近使用 ${item.last_used_at.slice(0, 19).replace('T', ' ')}` : ' · 从未使用'}
                    </div>
                  </div>
                  {!item.revoked && <button type="button" className="text-button destructive"
                    disabled={tokensBusy} onClick={() => setRevokeTarget(item)}>吊销</button>}
                  {item.revoked && <button type="button" className="text-button destructive"
                    disabled={tokensBusy} onClick={() => setRevokeTarget(item)}>删除</button>}
                </div>
              ))}
            </div>
            {tokens && !tokens.length && <p className="muted">
              还没有集成令牌。MCP 也可以直接使用登录令牌（7 天有效），但为每个工具生成独立令牌更安全——可随时吊销。
            </p>}
            <div className="row">
              <h3 className="sub-heading">MCP 审计日志</h3>
              <span className="grow" />
              <Segmented label="按结果筛选审计记录" options={AUDIT_FILTERS} value={auditFilter}
                disabled={tokensBusy} onChange={changeAuditFilter} />
              <button type="button" className="text-button" disabled={tokensBusy}
                onClick={() => loadTokens().catch((error) => setTokensMsg({ text: error.message, error: true }))}>刷新</button>
            </div>
            <p className="muted">
              记录本账户每次调用的工具、结果、来源与参数摘要，来源里注明所用的是哪个集成令牌或登录令牌。
              {isAdmin ? ' 管理员还能看到所有未携带有效凭证的调用尝试；账户之间的正常调用互相不可见。' : ''}
            </p>
            {auditLogs?.length > 0 && <>
              <div className="audit-scroll">
                <table className="audit-table">
                  <thead>
                    <tr><th>时间</th><th>工具</th><th>结果</th><th>来源</th><th>参数摘要</th></tr>
                  </thead>
                  <tbody>
                    {auditLogs.map((log) => (
                      <tr key={log.id}>
                        <td>{log.created_at.slice(5, 16).replace('T', ' ')}</td>
                        <td>{log.tool}</td>
                        <td><span className={`badge ${log.status === 'ok' ? 'green' : 'red'}`}>{AUDIT_CN[log.status] || log.status}</span></td>
                        <td>
                          {log.client_ip}
                          {log.credential && <small className="audit-credential">{log.credential}</small>}
                        </td>
                        <td className="audit-args">{log.args_summary}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <div className="row audit-foot">
                <span className="muted">
                  已显示 {auditLogs.length} 条{auditFilter === 'all' ? '' : `「${AUDIT_CN[auditFilter]}」`}记录
                </span>
                {auditHasMore && <button type="button" className="ghost" disabled={tokensBusy} onClick={loadMoreAudit}>加载更多</button>}
              </div>
            </>}
            {auditLogs && !auditLogs.length && <p className="muted">
              {auditFilter === 'all' ? '还没有 MCP 调用记录。' : `没有结果为「${AUDIT_CN[auditFilter]}」的调用记录。`}
            </p>}
            <ConfirmModal open={revokeTarget !== null}
              title={revokeTarget ? (revokeTarget.revoked
                ? `删除「${revokeTarget.name}」的令牌记录？`
                : `吊销「${revokeTarget.name}」？`) : ''}
              body={revokeTarget?.revoked
                ? '从列表中移除这条已吊销令牌的记录；审计日志保留，不受影响。'
                : '吊销后使用该令牌的客户端将立即失去访问能力；使用登录令牌的会话不受影响。'}
              confirm={revokeTarget?.revoked ? '删除' : '吊销'} danger
              onConfirm={revokeToken} onCancel={() => setRevokeTarget(null)} />
          </Section>}

          {tab === 'backup' && <Section id="backup" title="数据备份"
            desc="备份只保存在本机。包含本账户的记录、目标、待办、知识库、附件和设置。浏览器草稿和待整理收件箱不进入备份。">
            <div className="row">
              <button type="button" onClick={exportData} disabled={backupBusy}><Icon name="download" />下载备份</button>
              <button type="button" className="ghost" onClick={() => backupInput.current.click()} disabled={backupBusy}>选择备份文件</button>
              <input ref={backupInput} type="file" aria-label="备份文件" accept=".db" hidden onChange={selectBackup} />
            </div>
            {restore && <div className="panel-soft">
              <b>{restore.file.name}</b>
              {restore.preview.version > 0 && <p className="muted">
                备份大小 {fileSize(restore.file.size)} · {restore.preview.files} 个附件与图片，共 {fileSize(restore.preview.file_bytes)}。
              </p>}
              <RestoreSpace plan={restore.preview.space} stale={restore.stale} />
              {restoring && <RestoreProgress />}
              {restore.preview.version === 1 && restore.preview.missing?.length > 0 &&
                <p role="alert">旧版备份未包含完整的奖励、兑换、自定义成就或目标历史。恢复后可用余额可能偏高，请保留原实例。</p>}
              {restore.preview.version >= 2 && <p className="muted">
                {restore.preview.counts.rewards} 项奖励 · {restore.preview.counts.reward_redemptions} 次兑换 ·
                {restore.preview.counts.custom_achievements} 项自定义成就 · {restore.preview.counts.goal_snapshots} 条目标快照
              </p>}
              {restore.preview.version >= 3 && <p className="muted">
                {restore.preview.counts.plan_batches} 批计划与调整 · {restore.preview.counts.week_focus} 周成果计划 ·
                {restore.preview.counts.capture_receipts} 条待办与收件箱回执 · {restore.preview.counts.focus_timers} 个计时。
                {restore.preview.counts.focus_timers > 0 && '计时将以暂停状态恢复。'}
              </p>}
              {restore.preview.version >= 4 && <p className="muted">
                {restore.preview.counts.work_sessions} 段用时 · {restore.preview.counts.week_steps} 条成果步骤关联
              </p>}
              {restore.preview.version === 3 &&
                <p className="muted">旧版只保留每周最后选定的步骤和已填写的总用时，无法补回更早的步骤或分段明细。</p>}
              {restore.preview.version > 0 && restore.preview.version < 3 &&
                <p className="muted">旧版备份不含新版计划批次、每周成果、专注计时和收件箱回执。</p>}
              <p className="muted">{restore.preview.version
                ? `${restore.preview.counts.entries || 0} 条记录 · ${restore.preview.counts.goals || 0} 个目标 · ${restore.preview.counts.knowledge_notes || 0} 篇笔记。请在新账户完整恢复，原 PIN 仍可解锁私密记录。`
                : '这是旧版备份。可导入公开记录，已有记录会跳过。'}</p>
              <div className="row">
                <button type="button" onClick={importData}
                  disabled={backupBusy || restore.stale || restore.preview.space.state === 'short'}>{restore.preview.version ? '确认恢复' : '导入公开记录'}</button>
                {(restore.stale || restore.preview.space.state !== 'ready') &&
                  <button type="button" className="ghost" onClick={() => inspectBackup(restore.file)}
                    disabled={backupBusy}>重新检查空间</button>}
                <button type="button" className="text-button" onClick={() => setRestore(null)} disabled={backupBusy}>取消</button>
              </div>
            </div>}
            <Notice notice={backupNotice}>
              {backupNotice?.download && <> <a href={backupNotice.download} download className="inline-link">重新下载</a></>}
            </Notice>
            <RecoveryCheck key={growthRevision} busy={backupBusy} setBusy={setBackupBusy} />
            {isAdmin && backupCfg && <>
              <h3 className="sub-heading">自动备份</h3>
              <Check label="每天 02:30 自动备份全部账户（每个账户保留最近 14 份）"
                checked={backupCfg.auto_enabled}
                onChange={(e) => saveBackupCfg(e.target.checked)} />
              <p className="muted">自动备份会先在临时库演练恢复，核对记录数、关联、附件和成长值。通过后才替换当天备份，文件只保存在运行服务的电脑上。</p>
              {backupCfg.recent.length > 0 && <p className="muted">
                最近一次：{backupCfg.recent[0].file}（{backupCfg.recent[0].at.replace('T', ' ')}）
              </p>}
              {backupCfg.accounts?.some(a => a.export_failed || a.verify_error) && <p role="status">
                有账户的本地备份未完成。{backupCfg.auto_enabled
                  ? '服务运行时会在当天重试失败的备份。'
                  : '请检查设置后手动重试。'}
              </p>}
              {backupCfg.accounts?.length > 0 && <details>
                <summary>各账户最近备份 · {backupCfg.accounts.filter(a => a.at).length} / {backupCfg.accounts.length} 个账户有备份</summary>
                {backupCfg.accounts.map(a => <div key={a.user_id} className="row">
                  <strong>{a.username}</strong>
                  {a.at ? <small>{a.at.replace('T', ' ')} · {Math.ceil(a.bytes / 1024)} KB</small>
                    : <span className="badge warn">尚无备份</span>}
                  {a.verify_error ? <span className="badge warn">{a.verify_error}</span>
                    : a.verified_at ? <small>演练通过 · {a.verified_at.replace('T', ' ')}</small>
                    : a.at && <small>尚未演练</small>}
                  {a.can_verify && <button type="button" className="ghost" disabled={backupBusy}
                    onClick={() => verifyBackup(a)}>重新演练</button>}
                </div>)}
              </details>}
              <div className="row">
                <button type="button" className="ghost" onClick={backupNow} disabled={backupBusy}>立即备份到本机</button>
              </div>
            </>}
          </Section>}
        </div>
      </div>

      <ConfirmModal open={Boolean(confirm)} title={confirm?.title} body={confirm?.body}
        confirm={confirm?.confirm} danger={confirm?.danger}
        onConfirm={async () => { const action = confirm.action; setConfirm(null); await action() }}
        onCancel={() => setConfirm(null)} />
    </Page>
  )
}
