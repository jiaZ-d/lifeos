import { init, use } from 'echarts/core'
import { BarChart, HeatmapChart, LineChart, RadarChart } from 'echarts/charts'
import {
  CalendarComponent, GridComponent, LegendComponent, RadarComponent,
  TooltipComponent, VisualMapContinuousComponent,
} from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'

use([
  CanvasRenderer, BarChart, HeatmapChart, LineChart, RadarChart,
  CalendarComponent, GridComponent, LegendComponent, RadarComponent,
  TooltipComponent, VisualMapContinuousComponent,
])

export { init }
