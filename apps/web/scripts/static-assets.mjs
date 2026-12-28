import { cpSync, readFileSync, readdirSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { gzipSync } from 'node:zlib'

const web = fileURLToPath(new URL('..', import.meta.url))

export function copyEditorRuntime(dir) {
  for (const part of ['css', 'images', 'js']) {
    cpSync(join(web, 'node_modules/vditor/dist', part), join(dir, 'vditor/dist', part), { recursive: true })
  }
}

// The editor entry, CSS and dependencies already belong to the Vite graph.
// Only lazy, URL-addressed resources need copying. Keep originals for preview
// and for clients without gzip. No per-request compression or in-memory cache.
export function staticAssets() {
  return {
    name: 'lifeos-static-assets',
    apply: 'build',
    writeBundle({ dir }, bundle) {
      const assets = join(web, 'public')
      for (const file of readdirSync(assets)) {
        if (file !== 'vditor') cpSync(join(assets, file), join(dir, file), { recursive: true })
      }
      copyEditorRuntime(dir)

      const files = Object.keys(bundle).filter(name => /\.(js|css)$/.test(name))
      files.push('vditor/dist/js/lute/lute.min.js')
      for (const file of files) {
        const path = join(dir, file)
        const content = readFileSync(path)
        // Per-route stylesheets are smaller than most JS bundles.
        if (content.length < (file.endsWith('.css') ? 2 : 12) * 1024) continue
        writeFileSync(path + '.gz', gzipSync(content))
      }
    },
  }
}
