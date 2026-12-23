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
