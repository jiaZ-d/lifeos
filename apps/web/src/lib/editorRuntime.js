// Keep Vditor's expected language and typesetter IDs. The icon sprite belongs
// to this document, so closing an editor should not remove its script.
function script(id, path) {
  if (document.getElementById(id)) return Promise.resolve(true)
  return new Promise(resolve => {
    const node = document.createElement('script')
    node.src = '/vditor/dist/js/' + path
    node.async = false
    const finish = ok => {
      clearTimeout(timeout)
      node.onload = node.onerror = null
      if (ok) node.id = id
      else node.remove()
      resolve(ok)
    }
    const timeout = setTimeout(() => finish(false), 12000)
    node.onload = () => finish(true)
    node.onerror = () => finish(false)
    document.head.appendChild(node)
  })
}

// Start the small scripts alongside the editor module on an explicit edit.
let tools
function prepareEditorTools() {
  tools ??= Promise.all([
    script('vditorI18nScriptzh_CN', 'i18n/zh_CN.js'),
    script('lifeosEditorIcons', 'icons/ant.js'),
  ]).then(results => results.every(Boolean))
  return tools
}

// Start only on an explicit edit, in parallel with the editor module.
// A failed attempt must reach the first mount before becoming retryable.
let runtime
export function prepareEditorRuntime() {
  runtime ??= Promise.all([
    prepareEditorTools(),
    script('vditorLuteScript', 'lute/lute.min.js'),
  ])
  return runtime
}

export async function editorRuntime() {
  const attempt = prepareEditorRuntime()
  const [toolsReady, luteReady] = await attempt
  if (runtime === attempt) {
    if (!toolsReady) tools = null
    if (!toolsReady || !luteReady) runtime = null
  }
  return toolsReady && luteReady
}
