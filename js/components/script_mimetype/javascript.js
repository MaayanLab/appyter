import report_error from '@/extras/catalog-integration/report_error'

const evaled = new Set()

/**
 * Scripts written for jupyter which would only (re)load what the page already provides
 */
function redundant(el) {
  const src = el.getAttribute('src') || ''
  // jupyter notebook's own require.js (served by the notebook server, not here): the page provides requirejs
  if (/\/requirejs\/require(\.min)?\.js$/.test(src) && window.requirejs) return true
  // the page loads & configures MathJax (asynchronously), another copy (e.g. MathJax 3 included by plotly figures)
  //  conflicts with it
  if (/\/mathjax\//i.test(src) && (window.MathJax || document.querySelector('script[data-appyter-provides~="mathjax"]'))) return true
  // plotly.py's notebook init imports plotly.js from its cdn without the .js extension (403),
  //  figures load plotly.js themselves
  if (el.getAttribute('type') === 'module' && /^\s*import\s+(["'])https:\/\/cdn\.plot\.ly\/plotly-[^"']*\.min\1;?\s*$/.test(el.textContent)) return true
  return false
}

/**
 * Run a script from a notebook output like a browser (or jupyter) would: as a fresh script element
 *  replacing the original one, so that it runs in the global scope (scripts can define globals used
 *  by later scripts), `document.currentScript` is set and `type="module"` scripts work.
 */
export default async function JavascriptHandler(el) {
  const key = `${el.getAttribute('type') || ''}\n${el.getAttribute('src') || ''}\n${el.textContent}`
  if (evaled.has(key) || redundant(el)) return
  evaled.add(key)
  const script = document.createElement('script')
  for (const { name, value } of el.attributes) script.setAttribute(name, value)
  script.textContent = el.textContent
  // classic inline scripts run synchronously when inserted, errors they throw are dispatched to window
  const onerror = (evt) => {
    report_error({ type: 'javascript-cell', error: evt.error ? evt.error.toString() : evt.message })
  }
  // like the html parser, wait for external classic scripts to load before running later scripts
  //  (e.g. plotly figures load plotly.js, then use it)
  const blocking = script.src && script.type !== 'module' && !script.hasAttribute('async') && !script.hasAttribute('defer')
  const loaded = blocking && new Promise((resolve) => {
    script.addEventListener('load', resolve)
    script.addEventListener('error', () => {
      report_error({ type: 'javascript-cell', error: `failed to load ${script.src}` })
      resolve()
    })
  })
  window.addEventListener('error', onerror)
  try {
    el.replaceWith(script)
  } finally {
    window.removeEventListener('error', onerror)
  }
  if (loaded) await loaded
}
