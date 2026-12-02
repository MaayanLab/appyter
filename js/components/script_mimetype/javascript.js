import report_error from '@/extras/catalog-integration/report_error'

const evaled = new Set()

/**
 * Run a script from a notebook output like a browser (or jupyter) would: as a fresh script element
 *  replacing the original one, so that it runs in the global scope (scripts can define globals used
 *  by later scripts), `document.currentScript` is set and `type="module"` scripts work.
 */
export default async function JavascriptHandler(el) {
  const key = `${el.getAttribute('type') || ''}\n${el.textContent}`
  if (evaled.has(key)) return
  evaled.add(key)
  const script = document.createElement('script')
  for (const { name, value } of el.attributes) script.setAttribute(name, value)
  script.textContent = el.textContent
  // classic inline scripts run synchronously when inserted, errors they throw are dispatched to window
  const onerror = (evt) => {
    report_error({ type: 'javascript-cell', error: evt.error ? evt.error.toString() : evt.message })
  }
  window.addEventListener('error', onerror)
  try {
    el.replaceWith(script)
  } finally {
    window.removeEventListener('error', onerror)
  }
}
