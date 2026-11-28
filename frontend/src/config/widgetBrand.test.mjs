import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { runInNewContext } from 'node:vm'

test('Shunio SDK shares the legacy API and keeps origin-checked token exchange compatible', async () => {
  const elements = []
  const sent = []
  const events = new Map()
  const body = { appendChild(node) { node.parentNode = this }, removeChild() {} }
  const document = {
    body,
    currentScript: { src: 'https://service.example.com/shunio-widget.js', getAttribute() { return null } },
    createElement(tag) {
      const element = {
        tag, style: {}, setAttribute() {}, appendChild() {}, addEventListener() {},
        contentWindow: { postMessage(message, origin) { sent.push({ message, origin }) } },
      }
      elements.push(element)
      return element
    },
  }
  const window = {
    location: { origin: 'https://customer.example.com', href: 'https://customer.example.com/' },
    addEventListener(type, callback) { events.set(type, callback) },
    removeEventListener(type) { events.delete(type) },
  }
  runInNewContext(readFileSync(new URL('../../public/weknora-widget.js', import.meta.url), 'utf8'), {
    document, window, URL, console, setTimeout, clearTimeout,
  })
  assert.equal(window.Shunio, window.WeKnora)
  window.Shunio.init({ channel: 'channel-1', token: 'publish-token' })
  window.WeKnora.open()
  const iframe = elements.find(element => element.tag === 'iframe')
  assert.equal(iframe.src, 'https://service.example.com/embed/channel-1')
  const bootstrap = { source: iframe.contentWindow, data: { source: 'weknora-embed', type: 'bootstrap_request', channel_id: 'channel-1' } }
  events.get('message')({ ...bootstrap, origin: 'https://untrusted.example.com' })
  await Promise.resolve()
  assert.equal(sent.length, 0)
  events.get('message')({ ...bootstrap, origin: 'https://service.example.com' })
  await Promise.resolve()
  assert.equal(sent.length, 1)
  assert.equal(sent[0].origin, 'https://service.example.com')
  assert.equal(sent[0].message.source, 'weknora-host')
  assert.equal(sent[0].message.token, 'publish-token')
  window.Shunio.destroy()
  assert.equal(events.has('message'), false)
})
