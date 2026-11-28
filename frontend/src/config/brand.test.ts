import assert from 'node:assert/strict'
import test from 'node:test'
import { BRAND, brandLocaleMessages, brandText } from './brand.ts'

test('customer prose is branded while third-party services and wire names remain compatible', () => {
  assert.equal(brandText('欢迎使用 WeKnora，WeKnora 助手'), '欢迎使用 Shunio，Shunio 助手')
  assert.equal(brandText('WeKnora Cloud / WeKnoraCloud / X-WeKnora-Signature / aud=weknora'),
    'WeKnora Cloud / WeKnoraCloud / X-WeKnora-Signature / aud=weknora')
  assert.equal(brandText('weknora-app / weknora-ui / weknora-docreader'), 'shunio-app / shunio-ui / shunio-docreader')
})

test('locale branding preserves keys, arrays, placeholders and the upstream messages', () => {
  const original = { searchWeKnoraDocs: 'WeKnora {count}', weknoracloud: ['WeKnora Cloud', 'WeKnora'], count: 2 }
  assert.deepEqual(brandLocaleMessages(original), {
    searchWeKnoraDocs: 'Shunio {count}', weknoracloud: ['WeKnora Cloud', 'Shunio'], count: 2,
  })
  assert.equal(original.searchWeKnoraDocs, 'WeKnora {count}')
  assert.equal(BRAND.sandboxImage, 'shunio/sandbox:hqcw1127-v1.0.0')
})
