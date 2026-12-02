// Follow a text/event-stream of json messages until an `end` message, reconnecting as necessary.
//  We use fetch rather than EventSource so that we can send auth headers.
//  The server replays all events on (re)connect, so handlers should be idempotent.
// Returns a function which stops following.
export default function follow(url, { headers = async () => ({}), onMessage, onState = () => {} }) {
  let stopped = false
  const controller = new AbortController()
  ;(async () => {
    let delay = 1000
    while (!stopped) {
      let ended = false
      try {
        const res = await fetch(url, {
          headers: { Accept: 'text/event-stream', ...(await headers()) },
          cache: 'no-store',
          signal: controller.signal,
        })
        if (!res.ok) throw new Error(`${res.status} ${res.statusText}`)
        onState('connected')
        delay = 1000
        const reader = res.body.pipeThrough(new TextDecoderStream()).getReader()
        let buffer = ''
        while (!ended) {
          const { value, done } = await reader.read()
          if (done) break
          // only search the newly received text (and the character before it) for event boundaries
          let from = Math.max(0, buffer.length - 1)
          buffer += value
          let sep
          while ((sep = buffer.indexOf('\n\n', from)) !== -1) {
            const block = buffer.slice(0, sep)
            buffer = buffer.slice(sep + 2)
            from = 0
            const data = block
              .split('\n')
              .filter(line => line.startsWith('data:'))
              .map(line => line.slice(5).replace(/^ /, ''))
              .join('\n')
            if (!data) continue // e.g. a keep-alive comment
            const msg = JSON.parse(data)
            await onMessage(msg)
            if (msg.type === 'end') {
              ended = true
              break
            }
          }
        }
        if (ended) controller.abort()
      } catch (e) {
        if (stopped || ended) break
        console.warn(e)
      }
      if (stopped || ended) break
      onState('reconnecting')
      await new Promise(resolve => setTimeout(resolve, delay))
      delay = Math.min(delay * 2, 30000)
    }
  })()
  return () => {
    stopped = true
    controller.abort()
  }
}
