export default async function livereload(window) {
  const source = new EventSource(`${window._config.PREFIX}/livereload`)
  let connected = false
  source.addEventListener('open', () => {
    if (!connected) {
      console.debug('connected')
      connected = true
    } else {
      // the server restarted (e.g. it was reloaded)
      console.debug('reconnect')
      window.location.reload()
    }
  })
  source.addEventListener('livereload', () => {
    console.debug('livereload')
    window.location.reload()
  })
}
