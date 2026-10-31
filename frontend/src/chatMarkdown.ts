/** Accept a user's paired backtick fences even when code shares a delimiter's
 * line. Keep standard language-tagged fences and single-backtick code intact.
 * Only display text is normalized; the original prompt is sent to the model.
 */
export function normalizeUserCodeFences(source: string): string {
  let result = '', cursor = 0
  // A delimiter written inside a normal fenced block is literal code. Protect
  // those complete blocks before accepting the more relaxed same-line syntax.
  for (const opening of source.matchAll(/^ {0,3}(`{3,}|~{3,})([^\n]*)\n/gm)) {
    if (opening.index < cursor) continue
    const header = opening[2].trim()
    if (header && !/^[\w][\w+#.-]*(?:[ \t]+(?:title=|\{).*)?$/.test(header)) continue
    const closing = new RegExp(`^ {0,3}${opening[1][0]}{${opening[1].length},}[ \\t]*(?:\\n|$)`, 'gm')
    closing.lastIndex = opening.index + opening[0].length
    const end = closing.exec(source)
    if (!end) continue
    result += normalizePairedFences(source.slice(cursor, opening.index))
    cursor = end.index + end[0].length
    result += source.slice(opening.index, cursor)
  }
  return result + normalizePairedFences(source.slice(cursor))
}

function normalizePairedFences(source: string): string {
  return source.replace(/(?<![`\\])(`{3,})(?!`)([\s\S]*?)(?<!`)\1(?!`)/g, (whole, fence: string, body: string, offset: number) => {
    const firstNewline = body.indexOf('\n')
    const header = firstNewline < 0 ? body : body.slice(0, firstNewline)
    const hasLanguage = firstNewline >= 0 && /^[\w][\w+#.-]*[ \t]*$/.test(header)
    const startsOnOwnLine = source.slice(source.lastIndexOf('\n', offset - 1) + 1, offset).trim() === ''
    const endsOnOwnLine = /\n[ \t]*$/.test(body)
    if (startsOnOwnLine && (header.trim() === '' || hasLanguage) && endsOnOwnLine) return whole
    const language = hasLanguage ? header.trim() : ''
    const code = hasLanguage ? body.slice(firstNewline + 1) : body.replace(/^\r?\n/, '')
    const before = offset > 0 && source[offset - 1] !== '\n' ? '\n\n' : ''
    const after = source[offset + whole.length] && source[offset + whole.length] !== '\n' ? '\n\n' : ''
    return `${before}${fence}${language}\n${code.replace(/\n[ \t]*$/, '')}\n${fence}${after}`
  })
}
