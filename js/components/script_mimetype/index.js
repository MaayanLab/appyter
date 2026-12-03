import javascript from './javascript.js'
import ipywidgets_view from './ipywidgets_view.js'
import ipywidgets_state from './ipywidgets_state.js'

const script_mimetypes = {
  'application/javascript': javascript,
  'text/javascript': javascript,
  'module': javascript,
  'application/vnd.jupyter.widget-view+json': ipywidgets_view,
  'application/vnd.jupyter.widget-state+json': ipywidgets_state,
}

// These mimetypes can be safely ignored
const ignored_mimetypes = {
  // data used by other scripts (e.g. bokeh embeds its documents this way)
  'application/json': true,
}

export { script_mimetypes, ignored_mimetypes }
