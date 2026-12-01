import { readFile, readdir, stat } from 'node:fs/promises'
import { basename, dirname, isAbsolute, join, relative, resolve, sep } from 'node:path'

const reportName = /^check_report\.(json|md)$/i
const issueLevels = new Set(['error', 'warning', 'info'])

function parseMarkdown(text) {
  const file = text.match(/^\s*- 文件[：:]\s*`([^`]+)`/m)?.[1]
  if (!file || !/^# 排版检测报告\s*$/m.test(text)) throw new Error('invalid report')
  let slide = 0
  const issues = []
  for (const line of text.split(/\r?\n/)) {
    const page = line.match(/^### (?:第 (\d+) 页|全局)\s*$/)
    if (page) slide = Number(page[1] || 0)
    const row = line.match(/^\|\s*(error|warning|info)\s*\|(.*)\|\s*$/)
    if (!row) continue
    const [kind, element, detail, advice] = row[2].split(/(?<!\\)\|/).map(cell => cell.trim().replace(/\\\|/g, '|'))
    issues.push({ level: row[1], slide, kind, element, detail, advice })
  }
  const counts = Object.fromEntries([...text.matchAll(/\b(error|warning|info)\s+(\d+)\s*项/g)]
    .map(([, level, count]) => [level, Number(count)]))
  return { file, issues, counts }
}

function inside(root, file) {
  const part = relative(root, file)
  return part !== '..' && !part.startsWith('..' + sep) && !isAbsolute(part)
}

async function existingDeck(root, report, file) {
  if (typeof file !== 'string' || !/\.(?:pptx|pptm|potx|ppsm|ppsx)$/i.test(file)) return null
  const native = file.replace(/[\\/]/g, sep)
  const candidates = isAbsolute(native) ? [native] : [resolve(root, native), resolve(dirname(report), native)]
  for (const path of candidates) {
    if (inside(root, path) && await stat(path).then(s => s.isFile(), () => false)) return path
  }
  return null
}

async function linkedProject(deckPath) {
  if (!deckPath) return null
  const folder = dirname(deckPath)
  try {
    const manifest = join(folder, 'spps-project.json')
    if ((await stat(manifest)).size > 16384) return null
    const data = JSON.parse(await readFile(manifest, 'utf8'))
    if (data.schema !== 'spps-project/v1' || data.deck !== basename(deckPath)
        || !/^[A-Z]$/.test(data.candidate || '') || typeof data.plan !== 'string'
        || basename(data.plan) !== data.plan || data.plan.includes('\\') || data.plan.includes(':')
        || !data.plan.toLowerCase().endsWith('.json') || data.plan.toLowerCase() === 'spps-project.json') return null
    const plan = join(folder, data.plan)
    return (await stat(plan)).isFile() ? { plan, candidate: data.candidate } : null
  } catch { return null }
}

export async function latestReport(workspace, deck) {
  const root = resolve(workspace)
  const requested = deck ? resolve(root, deck) : null
  if (requested && !inside(root, requested)) return null
  const queue = [[root, 0]]
  const groups = new Map()
  for (let i = 0; i < queue.length && i < 900; i += 1) {
    const [dir, depth] = queue[i]
    const entries = await readdir(dir, { withFileTypes: true }).catch(() => [])
    for (const entry of entries) {
      if (entry.name.startsWith('.') || entry.name === 'node_modules') continue
      const path = join(dir, entry.name)
      if (entry.isDirectory() && depth < 5) queue.push([path, depth + 1])
      if (!entry.isFile() || !reportName.test(entry.name)) continue
      const meta = await stat(path).catch(() => null)
      if (!meta || meta.size > 4 * 1024 * 1024) continue
      const pair = groups.get(dir) || []
      pair.push({ path, mtime: meta.mtimeMs, json: /\.json$/i.test(entry.name) })
      groups.set(dir, pair)
    }
  }
  const newestFirst = (a, b) => b.mtime - a.mtime || Number(b.json) - Number(a.json)
  const ordered = [...groups.values()].map(pair => pair.sort(newestFirst)).sort((a, b) => newestFirst(a[0], b[0]))
  if (!ordered.length) return null
  // A Markdown-only run may leave older JSON. Search other folders only when matching a specific deck.
  const candidates = requested ? ordered.flat().sort(newestFirst) : ordered[0]
  for (const { path, json, mtime } of candidates) {
    try {
      const input = (await readFile(path, 'utf8')).replace(/^\uFEFF/, '')
      const data = json ? JSON.parse(input) : parseMarkdown(input)
      if (typeof data.file !== 'string' || !Array.isArray(data.issues)) continue
      const deckPath = await existingDeck(root, path, data.file)
      if (requested && (!deckPath || relative(requested, deckPath) !== '')) continue
      const deckMeta = deckPath ? await stat(deckPath).catch(() => null) : null
      const stale = Boolean(deckMeta && deckMeta.mtimeMs > mtime)
      const issues = data.issues.filter(issue => issue && issueLevels.has(issue.level)).map(issue => ({
        level: issue.level,
        slide: Number.isInteger(issue.slide) && issue.slide > 0 ? issue.slide : 0,
        ...Object.fromEntries(['kind', 'element', 'detail', 'advice'].map(key =>
          [key, typeof issue[key] === 'string' ? issue[key].slice(0, 1500) : ''])),
      }))
      const counts = Object.fromEntries([...issueLevels].map(level => {
        const declared = data.counts?.[level]
        return [level, Number.isInteger(declared) && declared >= 0 ? declared : issues.filter(issue => issue.level === level).length]
      }))
      return { name: basename(path), deck: basename(data.file.replace(/\\/g, '/')), deckPath, stale, project: await linkedProject(deckPath), counts, issues }
    } catch { /* try the companion file */ }
  }
  if (requested) return null
  throw new Error('invalid report')
}
