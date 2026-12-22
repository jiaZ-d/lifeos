import { useEffect } from 'react'

// 图表配色读取 CSS 变量，深浅色主题切换时通过 lifeos-theme 事件重绘。
export function chartColors() {
  const styles = getComputedStyle(document.documentElement)
  const css = (name, fallback) => styles.getPropertyValue(name).trim() || fallback
  return {
    primary: css('--chart-primary', '#1d6a52'),
    soft: css('--chart-soft', '#2b7c5c'),
    muted: css('--chart-muted', '#8ba29a'),
    text: css('--chart-text', '#5c716a'),
    grid: css('--chart-grid', '#e7efe9'),
    axis: css('--chart-axis', '#c6d6cc'),
    card: css('--card', '#ffffff'),
    greens: [
      css('--chart-g0', '#eaf2ec'),
      css('--chart-g1', '#bfe0cd'),
      css('--chart-g2', '#6fb592'),
      css('--chart-g3', '#2b7c5c'),
      css('--chart-g4', '#1d6a52'),
    ],
  }
}

// 按需加载 ECharts 并挂到 ref 上；deps 变化或主题切换时重建，窗口缩放时自适应。
// build 是函数：每次渲染时重新执行以取到当前主题的颜色。
export function useChart(ref, build, deps) {
  useEffect(() => {
    if (!ref.current) return undefined
    let chart
    let disposed = false
    const render = () => {
      import('./echarts.js').then((echarts) => {
        if (disposed || !ref.current) return
        if (chart) chart.dispose()
        chart = echarts.init(ref.current)
        chart.setOption(build())
      })
    }
    render()
    const onTheme = () => render()
    const onResize = () => chart?.resize()
    window.addEventListener('lifeos-theme', onTheme)
    window.addEventListener('resize', onResize)
    return () => {
      disposed = true
      window.removeEventListener('lifeos-theme', onTheme)
      window.removeEventListener('resize', onResize)
      chart?.dispose()
    }
  }, deps)
}
