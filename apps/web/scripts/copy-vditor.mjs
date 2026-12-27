// 开发服务器从 public 提供运行资源，生产构建直接复制同一组文件。
import { fileURLToPath } from 'node:url'
import { copyEditorRuntime } from './static-assets.mjs'

copyEditorRuntime(fileURLToPath(new URL('../public/', import.meta.url)))
console.log('vditor assets copied to public/vditor/dist')
