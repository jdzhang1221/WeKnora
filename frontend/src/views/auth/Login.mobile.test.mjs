import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'

const source = readFileSync(new URL('./Login.vue', import.meta.url), 'utf8')
const tabletStyles = source.slice(
  source.indexOf('@media (max-width: 768px)'),
  source.indexOf('@media (max-width: 480px)'),
)

test('phone login stacks the introduction and keeps the authentication panel full width', () => {
  assert.match(tabletStyles, /\.login-main\s*\{[\s\S]*?flex-direction:\s*column;/)
  assert.match(tabletStyles, /\.form-section\s*\{[\s\S]*?width:\s*100%;/)
  assert.doesNotMatch(tabletStyles, /order:\s*-1|padding-top:\s*64px/)
})

test('authentication introduction uses the customer platform without external or language actions', () => {
  const template = source.slice(0, source.indexOf('<script setup'))
  assert.match(template, /华勤财务智慧<\/span><span>审计平台/)
  assert.match(template, /Copyright © 2026 洛阳数牛科技有限公司 All Rights Reserved\./)
  assert.doesNotMatch(template, /github\.com|weknora\.weixin\.qq\.com|toggleLanguageMenu|header-logo|<swiper/)
})
