import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import ReactMarkdown from 'react-markdown'
import { normalizeUserCodeFences } from '../src/chatMarkdown.ts'

const render = (text: string) => renderToStaticMarkup(createElement(ReactMarkdown, null, normalizeUserCodeFences(text)))

test('same-line fences render all enclosed code as a block and leave surrounding prose outside', () => {
  const html = render('앞 설명 ``` // 코드입니다 int a = b; ``` 뒤 설명')
  assert.match(html, /<p>앞 설명<\/p>/)
  assert.match(html, /<pre><code> \/\/ 코드입니다 int a = b; \n<\/code><\/pre>/)
  assert.match(html, /<p>뒤 설명<\/p>/)
})

test('a comment on the opening fence line is preserved instead of parsed as language metadata', () => {
  const html = render('``` // 코드입니다\nint a = b;\n```\n일반 문장')
  assert.match(html, /<pre><code> \/\/ 코드입니다\nint a = b;/)
  assert.match(html, /<p>일반 문장<\/p>/)
})

test('standard language fences, blank lines, inline code and longer enclosing fences retain their meaning', () => {
  for (const source of ['```cpp\n// 코드입니다\nint a = b;\n```', '```\n// comment\n\ncode\n```', '````md\n```js\nhello\n```\n````', '일반 `inline` 코드', '\\```escaped\\```']) {
    assert.equal(normalizeUserCodeFences(source), source)
  }
})

test('multiple paired fences and fences whose closing delimiter shares a line remain separate', () => {
  const html = render('```one```\n\n```js\ntwo```\n\n마지막')
  assert.equal((html.match(/<pre>/g) ?? []).length, 2)
  assert.match(html, /class="language-js">two\n/)
  assert.match(html, /<p>마지막<\/p>/)
})

test('literal backticks inside standard fenced code never become closing delimiters', () => {
  for (const source of ['```js\nconst fence = "```";\nconst count = 1;\n```', '~~~md\n```literal```\n~~~', '```js title="example"\nconst s = "```";\n```']) {
    assert.equal(normalizeUserCodeFences(source), source)
  }
})
