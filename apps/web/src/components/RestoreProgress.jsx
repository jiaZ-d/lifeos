import React, { useEffect, useState } from 'react'
import { api } from '../api.js'

const stages = {
  waiting: '等待本机备份任务完成', export: '生成账户副本', checking: '核对备份结构',
  rows: '恢复数据', files: '写入附件与图片', index: '重建全文索引',
  commit: '提交恢复结果', verifying: '核对恢复结果和文件内容',
}

export function fileSize(bytes) {
  return bytes < 1024 * 1024 ? Math.ceil(bytes / 1024) + ' KiB' : (bytes / 1024 / 1024).toFixed(1) + ' MiB'
}

export function RestoreSpace({ plan, stale }) {
  const short = plan.state === 'short'
  return <div role={short || stale ? 'alert' : 'status'}>
    <strong>{stale ? '请重新检查本机空间' : short ? '本机空间不足'
      : plan.state === 'unknown' ? '部分磁盘的可用空间未知' : '本机空间预计足够'}</strong>
    {!stale && plan.volumes.map((volume, i) => <p className="muted" key={i}>
      {volume.areas.join('、')}预计需 {fileSize(volume.required_bytes)}，
      {volume.free_bytes == null ? '无法读取可用空间' : '可用 ' + fileSize(volume.free_bytes)}
      {volume.short_bytes > 0 && '，还差 ' + fileSize(volume.short_bytes)}。
    </p>)}
    <p className="muted">按上传前的可用空间估算，每个磁盘预留 {fileSize(plan.buffer_bytes)}。
      确认时会再次检查，写入失败会回滚。</p>
  </div>
}

export default function RestoreProgress() {
  const [state, setState] = useState(null)
  const [paused, setPaused] = useState(false)
  useEffect(() => {
    let active = true
    let timer
    async function poll() {
      try {
        const result = await api.get('/api/stats/restore-progress')
        if (!active) return
        if (result.stage !== 'idle') setState(result)
        setPaused(false)
      } catch {
        if (active) setPaused(true)
      }
      if (active) timer = setTimeout(poll, 500)
    }
    poll()
    return () => { active = false; clearTimeout(timer) }
  }, [])
  return <div className="restore-progress panel-soft" role="status">
    <strong>{paused ? '暂时无法读取进度，正在重试' : stages[state?.stage] || '正在准备恢复…'}</strong>
    {state?.total_rows > 0 && <label>数据 {state.rows} / {state.total_rows} 条
      <progress max={state.total_rows} value={state.rows} /></label>}
    {state?.total_bytes > 0 && <label>附件与图片 {fileSize(state.bytes)} / {fileSize(state.total_bytes)}
      <progress max={state.total_bytes} value={state.bytes} /></label>}
    <small className="muted">请保持服务运行，等候最终结果。</small>
  </div>
}
