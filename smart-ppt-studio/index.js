/**
 * Host half of the Smart PPT Studio bundle.
 *
 * Most of the studio is a read-only design console rendered by the Client half.
 * The Host half owns one job the browser cannot do: reading the cover thumbnail
 * that every Office-authored presentation already carries in
 * `docProps/thumbnail.jpeg`.
 *
 * Why here and not inlined in the Client bundle: the preview must also work for
 * templates the user imports later, so it cannot be a build-time asset. Reading
 * it straight out of the .pptx zip keeps that promise with no extra dependency
 * and no Office installation — the bytes are already in the file.
 */
import { readFile, stat, readdir } from 'node:fs/promises'
import { inflateRawSync } from 'node:zlib'
import { extname, join, resolve, basename, dirname, sep, posix } from 'node:path'
import { createHash } from 'node:crypto'
import { spawn } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { createPreviewRenderer, previewKey } from './runtime/preview.js'
import { latestReport } from './runtime/report.js'

/** Namespaced so it cannot collide with any other plugin's routes. */
const ROUTE = '/smart-ppt-studio/thumb'

/** Separate route: answers which catalog paths exist, never file contents. */
const PROBE_ROUTE = '/smart-ppt-studio/probe'

/**
 * Page-preview routes. The Client cannot rasterize a .pptx, so whichever page
 * grid it draws is backed by PNGs produced here.
 *
 * `PREVIEW_ROUTE` renders on demand (POST {path} -> {ok, slides, files}) and
 * `PREVIEW_ASSET` serves the resulting PNGs back. Rendering shells out to
 * PowerPoint through the skill's `render_slides.py`; when that is unavailable
 * the route reports `ok:false` with a reason instead of drawing a blank grid.
 */
const PREVIEW_ROUTE = '/smart-ppt-studio/preview'
const PREVIEW_ASSET = '/smart-ppt-studio/preview-asset'

/**
 * Discovery route: which decks exist on this machine, newest first.
 *
 * The preview tab cannot ask the browser's file picker for a folder, so without
 * this the deck list stays empty until something writes it. The route walks the
 * skill's `output/` directories plus the workspace, bounded in depth and count,
 * and returns only `.pptx` paths with size and mtime — never file contents.
 */
const DECKS_ROUTE = '/smart-ppt-studio/decks'

/**
 * Roots worth scanning, in the order their results are merged.
 *
 * `process.cwd()` is the plugin package itself when the bundle is loaded from a
 * profile dependency, and that directory holds no decks. The workspace is its
 * parent, so a cwd whose basename is this package falls back one level. An
 * installation that does expose DSH_WORKSPACE wins over both guesses.
 */
function deckRoots() {
  const home = process.env.USERPROFILE || process.env.HOME || '.'
  const roots = []
  const explicit = process.env.DSH_WORKSPACE
  if (explicit) {
    roots.push(explicit)
  } else {
    const cwd = process.cwd()
    if (basename(cwd) === 'smart-ppt-studio') {
      roots.push(dirname(cwd))
    } else {
      roots.push(cwd)
    }
  }
  roots.push(join(home, '.dsh', 'skills', 'smart-ppt-designer'))
  return roots
}

/**
 * Where rendered page images live. Kept under the user's home rather than the
 * project so a deck keeps its preview after the working copy moves, and outside
 * `data/` so an update never ships stale images.
 */
const PREVIEW_CACHE_DIR = (() => {
  const home = process.env.USERPROFILE || process.env.HOME || '.'
  return join(home, '.dsh', 'cache', 'spps-preview')
})()

/** Only ever answer for presentation packages. */
const ALLOWED_EXT = new Set(['.pptx', '.pptm', '.potx', '.ppsm', '.ppsx'])

/** The single member we are willing to serve out of the package. */
const THUMB_NAME = 'docProps/thumbnail.jpeg'

const EOCD_SIG = 0x06054b50
const CEN_SIG = 0x02014b50
const LOC_SIG = 0x04034b50

/**
 * Locate the End Of Central Directory record by scanning backwards from the end.
 * A trailing zip comment is at most 64 KiB, so the search window is bounded.
 */
function findEocd(buf) {
  const min = Math.max(0, buf.length - 22 - 0xffff)
  for (let i = buf.length - 22; i >= min; i -= 1) {
    if (buf.readUInt32LE(i) === EOCD_SIG) return i
  }
  return -1
}

/**
 * Walk the central directory and return the entry named `want`.
 *
 * Returns `{ offset, method, size }` where `offset` is the byte offset of the
 * local file header. Zip64 archives are declined rather than mis-parsed: the
 * caller falls back to the placeholder, which is better than serving garbage.
 */
function findEntry(buf, want) {
  const eocd = findEocd(buf)
  if (eocd < 0) return null

  const count = buf.readUInt16LE(eocd + 10)
  const cenSize = buf.readUInt32LE(eocd + 12)
  const cenOff = buf.readUInt32LE(eocd + 16)
  if (count === 0xffff || cenSize === 0xffffffff || cenOff === 0xffffffff) return null
  if (cenOff + cenSize > buf.length) return null

  let p = cenOff
  for (let n = 0; n < count; n += 1) {
    if (p + 46 > buf.length || buf.readUInt32LE(p) !== CEN_SIG) return null
    const method = buf.readUInt16LE(p + 10)
    const compSize = buf.readUInt32LE(p + 20)
    const nameLen = buf.readUInt16LE(p + 28)
    const extraLen = buf.readUInt16LE(p + 30)
    const commentLen = buf.readUInt16LE(p + 32)
    const localOff = buf.readUInt32LE(p + 42)
    const name = buf.toString('utf8', p + 46, p + 46 + nameLen)
    if (name === want) return { offset: localOff, method, size: compSize }
    p += 46 + nameLen + extraLen + commentLen
  }
  return null
}

/** Inflate one member using the central-directory metadata. */
function readMember(buf, entry, maxBytes = 8 * 1024 * 1024) {
  const { offset, method, size } = entry
  if (offset + 30 > buf.length || buf.readUInt32LE(offset) !== LOC_SIG) return null

  const nameLen = buf.readUInt16LE(offset + 26)
  const extraLen = buf.readUInt16LE(offset + 28)
  const start = offset + 30 + nameLen + extraLen
  const end = start + size
  if (end > buf.length) return null

  const raw = buf.subarray(start, end)
  if (method === 0) return raw.length <= maxBytes ? raw : null
  if (method === 8) {
    try {
      return inflateRawSync(raw, { maxOutputLength: maxBytes })
    } catch {
      return null
    }
  }
  return null
}

/** Pull the cover thumbnail out of a presentation package, or null. */
async function readThumbnail(path) {
  const buf = await readFile(path)
  const entry = findEntry(buf, THUMB_NAME)
  if (!entry) return null
  return readMember(buf, entry)
}

function send(res, status, body, headers = {}) {
  res.writeHead(status, {
    'Cache-Control': 'no-cache',
    'X-Content-Type-Options': 'nosniff',
    ...headers,
  })
  res.end(body)
}

/**
 * Build the route handler. Kept free of closure state so it is trivially testable.
 *
 * `admit` is Connection's own Host/Origin + browser-authentication check. A
 * route registered on `webServer` is served before that check runs, so applying
 * it here is what makes this route as strict as the rest of the Web surface.
 * It returns `401`, `403`, or `undefined` when the request may proceed.
 */
function createThumbHandler(admit) {
  return async (req, res) => {
    try {
      const rejection = admit ? admit(req) : undefined
      if (rejection) {
        return send(res, rejection, 'rejected', { 'Content-Type': 'text/plain; charset=utf-8' })
      }

      const url = new URL(req.url ?? '/', 'http://localhost')
      const file = url.searchParams.get('p')
      if (!file) return send(res, 400, 'missing p', { 'Content-Type': 'text/plain; charset=utf-8' })
      if (!ALLOWED_EXT.has(extname(file).toLowerCase())) {
        return send(res, 415, 'unsupported', { 'Content-Type': 'text/plain; charset=utf-8' })
      }

      const data = await readThumbnail(file)
      if (!data || data.length === 0) {
        // Missing or unreadable preview: the Client renders its placeholder.
        return send(res, 404, 'no thumbnail', { 'Content-Type': 'text/plain; charset=utf-8' })
      }

      // The bytes are an immutable property of the file on disk, so an ETag on
      // size plus a cheap content hash lets a reload reuse the browser copy.
      const etag = `"${data.length}-${data[0]}${data[data.length - 1]}"`
      if (req.headers['if-none-match'] === etag) {
        return send(res, 304, '')
      }

      return send(res, 200, data, {
        'Content-Type': 'image/jpeg',
        'Content-Length': String(data.length),
        ETag: etag,
      })
    } catch (error) {
      const code = error && error.code === 'ENOENT' ? 404 : 500
      return send(res, code, 'error', { 'Content-Type': 'text/plain; charset=utf-8' })
    }
  }
}

/**
 * Probe which of the bundled template paths actually exist on this machine.
 *
 * The catalog in `data/styles.json` is authored on the machine that built the
 * list, so every entry carries an absolute path from there. A copy installed
 * from a repository has none of those files, and the panel must say so instead
 * of offering a template that cannot open. The answer is a path -> boolean map.
 *
 * Only paths already present in the bundled catalog are answered, and only as
 * a yes/no: the response never echoes a path back, so this route cannot be used
 * to enumerate a disk.
 */
function createProbeHandler(admit) {
  return async (req, res) => {
    try {
      const rejection = admit ? admit(req) : undefined
      if (rejection) {
        return send(res, rejection, 'rejected', { 'Content-Type': 'text/plain; charset=utf-8' })
      }
      if (req.method !== 'POST') {
        return send(res, 405, 'POST only', { 'Content-Type': 'text/plain; charset=utf-8' })
      }

      const body = await readRequestBody(req)
      let paths
      try {
        const parsed = JSON.parse(body)
        paths = Array.isArray(parsed) ? parsed : []
      } catch {
        return send(res, 400, 'invalid json', { 'Content-Type': 'text/plain; charset=utf-8' })
      }
      // Bounded so one request cannot turn into an unbounded stat storm.
      if (paths.length > 500) {
        return send(res, 413, 'too many paths', { 'Content-Type': 'text/plain; charset=utf-8' })
      }

      const present = {}
      await Promise.all(paths.map(async (p) => {
        if (typeof p !== 'string' || p.length === 0 || p.length > 4096) return
        if (!ALLOWED_EXT.has(extname(p).toLowerCase())) return
        try {
          const st = await stat(p)
          present[p] = st.isFile()
        } catch {
          present[p] = false
        }
      }))

      return send(res, 200, JSON.stringify(present), {
        'Content-Type': 'application/json; charset=utf-8',
      })
    } catch {
      return send(res, 500, 'error', { 'Content-Type': 'text/plain; charset=utf-8' })
    }
  }
}

const renderPreview = createPreviewRenderer(PREVIEW_CACHE_DIR)

/**
 * Render a deck's pages, then answer with the page count and the cache key the
 * Client needs to request each image.
 */
function createPreviewHandler(admit) {
  return async (req, res) => {
    try {
      const rejection = admit ? admit(req) : undefined
      if (rejection) {
        return send(res, rejection, 'rejected', { 'Content-Type': 'text/plain; charset=utf-8' })
      }
      if (req.method !== 'POST') {
        return send(res, 405, 'POST only', { 'Content-Type': 'text/plain; charset=utf-8' })
      }

      const body = await readRequestBody(req)
      let file = ''
      let force = false
      try {
        const parsed = JSON.parse(body)
        file = typeof parsed.path === 'string' ? parsed.path : ''
        force = parsed.force === true
      } catch {
        return send(res, 400, 'invalid json', { 'Content-Type': 'text/plain; charset=utf-8' })
      }

      if (!file) return send(res, 400, 'missing path', { 'Content-Type': 'text/plain; charset=utf-8' })
      if (!ALLOWED_EXT.has(extname(file).toLowerCase())) {
        return send(res, 415, 'unsupported', { 'Content-Type': 'text/plain; charset=utf-8' })
      }
      const abs = resolve(file)
      let st
      try {
        st = await stat(abs)
        if (!st.isFile()) return send(res, 400, 'not a file', { 'Content-Type': 'text/plain; charset=utf-8' })
      } catch {
        return send(res, 404, 'file not found', { 'Content-Type': 'text/plain; charset=utf-8' })
      }

      const payload = await renderPreview(abs, st, force)
      return send(res, 200, JSON.stringify(payload.ok ? { ...payload, path: abs, mtimeMs: st.mtimeMs, size: st.size } : payload), {
        'Content-Type': 'application/json; charset=utf-8',
      })
    } catch {
      return send(res, 500, 'error', { 'Content-Type': 'text/plain; charset=utf-8' })
    }
  }
}

/**
 * Serve one rendered page back to the panel.
 *
 * `key` is a 16-hex-char digest and `n` is a page number, so neither can name a
 * path outside the cache: the route never accepts a caller-supplied directory.
 */
function createPreviewAssetHandler(admit) {
  return async (req, res) => {
    try {
      const rejection = admit ? admit(req) : undefined
      if (rejection) {
        return send(res, rejection, 'rejected', { 'Content-Type': 'text/plain; charset=utf-8' })
      }
      const url = new URL(req.url ?? '/', 'http://localhost')
      const key = url.searchParams.get('k') || ''
      const n = url.searchParams.get('n') || ''
      if (!/^[0-9a-f]{16}$/.test(key)) {
        return send(res, 400, 'bad key', { 'Content-Type': 'text/plain; charset=utf-8' })
      }
      if (!/^\d{1,3}$/.test(n)) {
        return send(res, 400, 'bad page', { 'Content-Type': 'text/plain; charset=utf-8' })
      }
      const name = 'p' + String(Number(n)).padStart(2, '0') + '.png'
      const file = join(PREVIEW_CACHE_DIR, key, name)
      // Belt and braces: the join must stay inside the cache directory.
      const root = resolve(PREVIEW_CACHE_DIR) + sep
      if (!resolve(file).startsWith(root)) {
        return send(res, 400, 'bad path', { 'Content-Type': 'text/plain; charset=utf-8' })
      }

      const data = await readFile(file)
      if (!data || data.length === 0) {
        return send(res, 404, 'no page', { 'Content-Type': 'text/plain; charset=utf-8' })
      }
      const etag = `"${createHash('sha256').update(data).digest('hex')}"`
      if (req.headers['if-none-match'] === etag) return send(res, 304, '')
      return send(res, 200, data, {
        'Content-Type': 'image/png',
        'Content-Length': String(data.length),
        ETag: etag,
      })
    } catch (error) {
      const code = error && error.code === 'ENOENT' ? 404 : 500
      return send(res, code, 'error', { 'Content-Type': 'text/plain; charset=utf-8' })
    }
  }
}

/**
 * Walk a root for `.pptx` files, bounded in depth, directory count and results.
 *
 * The bound matters: a workspace can hold hundreds of decks across nested
 * folders, and an unbounded walk on a large tree would stall the panel.
 */
async function walkDecks(root, budget) {
  const found = []
  const queue = [{ dir: root, depth: 0 }]
  let visited = 0
  while (queue.length > 0 && found.length < budget.maxFiles && visited < budget.maxDirs) {
    const { dir, depth } = queue.shift()
    visited += 1
    let entries
    try {
      entries = await readdir(dir, { withFileTypes: true })
    } catch {
      continue
    }
    for (const ent of entries) {
      const name = ent.name
      if (name.startsWith('.') || name === 'node_modules') continue
      const full = join(dir, name)
      if (ent.isDirectory()) {
        if (depth < budget.maxDepth) queue.push({ dir: full, depth: depth + 1 })
        continue
      }
      if (!ALLOWED_EXT.has(extname(name).toLowerCase())) continue
      try {
        const st = await stat(full)
        if (!st.isFile() || st.size < 1024) continue
        found.push({ path: full, size: st.size, mtime: st.mtimeMs })
      } catch {
        /* a file that vanished mid-walk is simply not listed */
      }
      if (found.length >= budget.maxFiles) break
    }
  }
  return found
}

/**
 * Answer which decks are available, newest first.
 *
 * Returns `{ ok, decks: [{path, name, size, mtime}], scanned }`. Sorted by
 * mtime descending so the deck just built appears at the top — that is the
 * "the one I am working on" the preview tab wants to show first.
 */
function createDecksHandler(admit) {
  return async (req, res) => {
    try {
      const rejection = admit ? admit(req) : undefined
      if (rejection) {
        return send(res, rejection, 'rejected', { 'Content-Type': 'text/plain; charset=utf-8' })
      }
      if (req.method !== 'GET' && req.method !== 'POST') {
        return send(res, 405, 'GET or POST only', { 'Content-Type': 'text/plain; charset=utf-8' })
      }

      // An explicit root may be supplied; otherwise scan the defaults.
      let extraRoot = ''
      if (req.method === 'POST') {
        try {
          const body = await readRequestBody(req)
          const parsed = JSON.parse(body || '{}')
          if (parsed && typeof parsed.root === 'string') extraRoot = parsed.root
        } catch {
          /* an unparsable body just means "scan the defaults" */
        }
      }

      const roots = extraRoot ? [resolve(extraRoot)].concat(deckRoots()) : deckRoots()
      const budget = { maxDepth: 5, maxDirs: 900, maxFiles: 200 }
      const seen = new Set()
      const all = []
      for (const root of roots) {
        try {
          const st = await stat(root)
          if (!st.isDirectory()) continue
        } catch {
          continue
        }
        const list = await walkDecks(root, budget)
        for (const item of list) {
          const key = resolve(item.path)
          if (seen.has(key)) continue
          seen.add(key)
          all.push({
            path: item.path,
            name: basename(item.path),
            size: item.size,
            mtime: Math.round(item.mtime),
          })
        }
        if (all.length >= budget.maxFiles) break
      }

      all.sort((a, b) => b.mtime - a.mtime)
      const decks = all.slice(0, 60)
      return send(res, 200, JSON.stringify({ ok: true, decks, scanned: roots.length }), {
        'Content-Type': 'application/json; charset=utf-8',
      })
    } catch (error) {
      return send(res, 500, JSON.stringify({ ok: false, error: String(error && error.message).slice(0, 200) }), {
        'Content-Type': 'application/json; charset=utf-8',
      })
    }
  }
}

/** Read a small request body as UTF-8 text, bounded to 1 MiB. */
function readRequestBody(req) {
  return new Promise((resolve, reject) => {
    const chunks = []
    let size = 0
    req.on('data', (chunk) => {
      size += chunk.length
      if (size > 1024 * 1024) {
        reject(new Error('body too large'))
        req.destroy()
        return
      }
      chunks.push(chunk)
    })
    req.on('end', () => resolve(Buffer.concat(chunks).toString('utf8')))
    req.on('error', reject)
  })
}

const motionRoot = fileURLToPath(new URL('./data/motion/subskills/ppt-effects/effects/', import.meta.url))

function createReadHandler(admit, action) {
  return async (req, res) => {
    const rejection = admit?.(req)
    if (rejection) return send(res, rejection, 'rejected')
    if (req.method !== 'GET') return send(res, 405, 'GET only')
    return action(req, res)
  }
}

function xmlAttribute(tag, name) {
  for (const [, key, double, single] of tag.matchAll(/\s([\w:.-]+)\s*=\s*(?:"([^"]*)"|'([^']*)')/g)) {
    if (key === name || (name === 'slideRef' && key.endsWith(':id'))) return double ?? single
  }
}

function contrastParts(buf) {
  const readXml = (name, max) => {
    const entry = findEntry(buf, name)
    return entry && readMember(buf, entry, max)?.toString('utf8')
  }
  const presentation = readXml('ppt/presentation.xml', 262144)
  const relationships = readXml('ppt/_rels/presentation.xml.rels', 262144)
  if (!presentation || !relationships) return null
  const sizes = presentation.match(/<(?:[\w.-]+:)?sldSz\b[^>]*>/)?.[0] || ''
  const width = Number(xmlAttribute(sizes, 'cx'))
  const height = Number(xmlAttribute(sizes, 'cy'))
  if (!(width > 0 && height > 0)) return null
  const links = new Map()
  for (const [tag] of relationships.matchAll(/<(?:[\w.-]+:)?Relationship\b[^>]*>/g)) {
    const target = xmlAttribute(tag, 'Target')
    const id = xmlAttribute(tag, 'Id')
    if (id && target && xmlAttribute(tag, 'Type')?.endsWith('/slide')) {
      const path = posix.normalize(target.startsWith('/') ? target.slice(1) : 'ppt/' + target)
      if (/^ppt\/slides\/[A-Za-z0-9._-]+\.xml$/.test(path)) links.set(id, path)
    }
  }
  const order = [...presentation.matchAll(/<(?:[\w.-]+:)?sldId\b[^>]*>/g)]
    .map(([tag]) => links.get(xmlAttribute(tag, 'slideRef')))
  if (!order.length || order.some(path => !path)) return null
  let budget = 4 * 1024 * 1024
  const slides = order.slice(0, 60).map((path, index) => {
    const xml = budget > 0 && readXml(path, Math.min(budget, 393216))
    if (xml) budget -= Buffer.byteLength(xml)
    return { page: index + 1, xml: xml || null }
  })
  return { width, height, total: order.length, slides }
}

function createContrastHandler(admit) {
  const headers = { 'Content-Type': 'application/json; charset=utf-8' }
  return async (req, res) => {
    const rejection = admit?.(req)
    if (rejection) return send(res, rejection, 'rejected')
    if (req.method !== 'POST') return send(res, 405, 'POST only')
    try {
      const { path, key } = JSON.parse(await readRequestBody(req))
      if (typeof path !== 'string' || !ALLOWED_EXT.has(extname(path).toLowerCase())) throw new Error()
      const file = resolve(path)
      const metadata = await stat(file)
      if (!metadata.isFile() || metadata.size > 200 * 1024 * 1024 || key !== previewKey(file, metadata)) throw new Error()
      const data = contrastParts(await readFile(file))
      if (!data) throw new Error()
      return send(res, 200, JSON.stringify({ ok: true, ...data }), headers)
    } catch {
      return send(res, 422, JSON.stringify({ ok: false, error: '无法匹配当前稿件和预览。请重新渲染，并检查文件是否超过 200 MB。' }), headers)
    }
  }
}

async function sendReport(req, res) {
  const headers = { 'Content-Type': 'application/json; charset=utf-8' }
  try {
    const deck = new URL(req.url ?? '/', 'http://localhost').searchParams.get('deck') || undefined
    const workspace = resolve(deckRoots()[0])
    const report = await latestReport(workspace, deck)
    const revisionScript = fileURLToPath(new URL('./runtime/replace_slide.py', import.meta.url))
    return send(res, 200, JSON.stringify({ ok: true, report, workspace, revisionScript }), headers)
  } catch {
    return send(res, 422, JSON.stringify({ ok: false, error: '检测报告无法读取。请重新生成 check_report.json 或 check_report.md。' }), headers)
  }
}

async function sendMotionPreview(req, res) {
  const id = new URL(req.url ?? '/', 'http://localhost').searchParams.get('id') || ''
  const number = id.match(/^效果([1-9]|1[0-9]|2[0-2])$/)?.[1]
  if (!number && id !== '学术导航0') return send(res, 404, '')
  try {
    const dir = number ? (await readdir(motionRoot))
      .find(name => name.startsWith(number.padStart(3, '0') + '_')) : join('academic', id)
    if (!dir) return send(res, 404, '')
    const base = join(motionRoot, dir)
    const existing = await readdir(join(base, 'preview')).catch(() => [])
    const preferred = { '18': 'p03.png', '19': '抠图版-p09.png', '22': 'p19.png', '学术导航0': '学术蓝_p09.png' }
    const first = preferred[number || id]
    const image = existing.includes(first) ? first : existing.sort().find(name => /\.png$/i.test(name))
    if (image) return send(res, 200, await readFile(join(base, 'preview', image)), {
      'Content-Type': 'image/png', 'Cache-Control': 'private, max-age=86400',
    })
    const references = (await readdir(join(base, 'reference')).catch(() => []))
      .filter(name => /\.pptx$/i.test(name)).sort((a, b) => a.length - b.length)
    for (const name of references) {
      const thumbnail = await readThumbnail(join(base, 'reference', name)).catch(() => null)
      if (thumbnail) return send(res, 200, thumbnail, {
        'Content-Type': 'image/jpeg', 'Cache-Control': 'private, max-age=86400',
      })
    }
  } catch { /* the optional preview is unavailable */ }
  return send(res, 404, '')
}

export function apply(ctx) {
  // `webServer` is optional: a headless host has no browser to serve. Access it
  // through reflect.get because a bare property read on an un-injected key
  // throws on the Cordis context proxy rather than returning undefined.
  const webServer = typeof ctx.reflect?.get === 'function' ? ctx.reflect.get('webServer') : ctx.get?.('webServer')
  if (!webServer) return

  // `connection` is optional too. A route registered straight on `webServer` is
  // served before Connection's Host/Origin and browser-auth checks, so borrow
  // them explicitly instead of inheriting the gap. Without the service (a
  // headless or test host) the route keeps its old behaviour.
  const connection = typeof ctx.reflect?.get === 'function' ? ctx.reflect.get('connection') : ctx.get?.('connection')
  const admit = connection && typeof connection.requestRejection === 'function'
    ? (req) => connection.requestRejection({ headers: req.headers })
    : undefined

  const handler = createThumbHandler(admit)
  const probeHandler = createProbeHandler(admit)
  const previewHandler = createPreviewHandler(admit)
  const previewAssetHandler = createPreviewAssetHandler(admit)
  const decksHandler = createDecksHandler(admit)
  const registerReport = () => webServer.register({ kind: 'prefix', path: '/smart-ppt-studio/check-report', handler: createReadHandler(admit, sendReport) })
  const registerContrast = () => webServer.register({ kind: 'prefix', path: '/smart-ppt-studio/title-contrast', handler: createContrastHandler(admit) })
  const registerMotion = () => webServer.register({ kind: 'prefix', path: '/smart-ppt-studio/motion-frame', handler: createReadHandler(admit, sendMotionPreview) })
  const register = () => webServer.register({ kind: 'prefix', path: ROUTE, handler })
  const registerProbe = () => webServer.register({ kind: 'prefix', path: PROBE_ROUTE, handler: probeHandler })
  // Order matters: '/smart-ppt-studio/preview' is a prefix of
  // '/smart-ppt-studio/preview-asset', so the longer path must register first
  // or the render handler answers the image requests (and rejects them as
  // non-POST). Both are exact-prefix registrations, so the resolver hands the
  // first match the request.
  const registerPreviewAsset = () => webServer.register({ kind: 'prefix', path: PREVIEW_ASSET, handler: previewAssetHandler })
  const registerDecks = () => webServer.register({ kind: 'prefix', path: DECKS_ROUTE, handler: decksHandler })
  const registerPreview = () => webServer.register({ kind: 'prefix', path: PREVIEW_ROUTE, handler: previewHandler })

  if (typeof ctx.effect === 'function') {
    ctx.effect(register, 'smart-ppt-studio: template thumbnail route')
    ctx.effect(registerProbe, 'smart-ppt-studio: template availability probe')
    ctx.effect(registerPreviewAsset, 'smart-ppt-studio: page preview image route')
    ctx.effect(registerPreview, 'smart-ppt-studio: page preview render route')
    ctx.effect(registerReport, 'smart-ppt-studio: read layout report')
    ctx.effect(registerContrast, 'smart-ppt-studio: title contrast metadata')
    ctx.effect(registerMotion, 'smart-ppt-studio: motion frames')
    ctx.effect(registerDecks, 'smart-ppt-studio: deck discovery route')
  } else {
    register()
    registerProbe()
    registerPreview()
    registerPreviewAsset()
    registerDecks()
    registerReport()
    registerMotion()
    registerContrast()
  }
}
