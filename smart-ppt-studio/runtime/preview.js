import { access, copyFile, mkdir, mkdtemp, readFile, readdir, rename, rm, stat, writeFile } from 'node:fs/promises'
import { constants } from 'node:fs'
import { delimiter, join, resolve } from 'node:path'
import { pathToFileURL, fileURLToPath } from 'node:url'
import { spawn } from 'node:child_process'
import { createHash, randomUUID } from 'node:crypto'

const windows = process.platform === 'win32'
const missing = '页面预览需要 LibreOffice（soffice）和 Poppler（pdftoppm）。安装后重新打开插件。Windows 也可使用 PowerPoint 桌面版、Python 和 pywin32。'
const bundledCom = fileURLToPath(new URL('./render_com.py', import.meta.url))

async function executable(names) {
  for (const name of names.filter(Boolean)) {
    try {
      if (!(await stat(name)).isFile()) continue
      await access(name, constants.X_OK)
      return resolve(name)
    } catch { /* try the next path */ }
  }
}

function onPath(name) {
  return (process.env.PATH || '').split(delimiter).filter(Boolean)
    .map(dir => join(dir.replace(/^"|"$/g, ''), windows ? name + '.exe' : name))
}

function run(command, args) {
  return new Promise((resolveRun, reject) => {
    const child = spawn(command, args, { windowsHide: true, stdio: 'ignore' })
    let expired = false
    const timer = setTimeout(() => { expired = true; child.kill() }, 120000)
    child.once('error', error => { clearTimeout(timer); reject(error) })
    child.once('close', code => {
      clearTimeout(timer)
      if (code === 0 && !expired) resolveRun()
      else reject(new Error(expired ? 'timeout' : 'conversion failed'))
    })
  })
}

async function libreOffice(input, stage, office, ppm) {
  const profile = pathToFileURL(join(stage, 'lo-profile')).href
  await run(office, ['-env:UserInstallation=' + profile, '--headless', '--convert-to', 'pdf', '--outdir', stage, input])
  await run(ppm, ['-png', '-scale-to', '1280', join(stage, 'deck.pdf'), join(stage, 'slide')])
  const files = (await readdir(stage)).filter(name => /^slide-\d+\.png$/.test(name))
    .sort((a, b) => Number(a.slice(6, -4)) - Number(b.slice(6, -4)))
  for (const [i, name] of files.entries()) {
    await rename(join(stage, name), join(stage, 'p' + String(i + 1).padStart(2, '0') + '.png'))
  }
  await rm(join(stage, 'lo-profile'), { recursive: true, force: true })
  await rm(join(stage, 'deck.pdf'), { force: true })
}

export function previewKey(file, metadata) {
  return createHash('sha256').update(JSON.stringify([file, metadata.mtimeMs, metadata.size])).digest('hex').slice(0, 16)
}

async function cachedPages(dir) {
  try {
    const { slides } = JSON.parse(await readFile(join(dir, 'manifest.json'), 'utf8'))
    if (Number.isInteger(slides) && slides > 0 && slides <= 999
        && (await stat(join(dir, 'p' + String(slides).padStart(2, '0') + '.png'))).size > 0) return slides
  } catch { /* cache is absent or incomplete */ }
  return 0
}

export function createPreviewRenderer(cache) {
  const pending = new Map()
  let comQueue = Promise.resolve()
  async function render(file, key, force) {
    const target = join(cache, key)
    const existing = await cachedPages(target)
    if (!force && existing) return { ok: true, slides: existing, key, cached: true }
    const office = await executable([
      process.env.SPPS_SOFFICE, ...onPath('soffice'),
      ...[process.env.ProgramFiles, process.env['ProgramFiles(x86)']].filter(Boolean)
        .map(dir => join(dir, 'LibreOffice', 'program', 'soffice.exe')),
      ...(!windows ? ['/Applications/LibreOffice.app/Contents/MacOS/soffice', '/usr/bin/libreoffice'] : []),
    ])
    const ppm = office && await executable([process.env.SPPS_PDFTOPPM, ...onPath('pdftoppm')])
    const python = windows && await executable([
      process.env.SPPS_PYTHON,
      ...(process.env.LOCALAPPDATA ? [join(process.env.LOCALAPPDATA, 'Programs', 'Python', 'Python311', 'python.exe')] : []),
      ...onPath('python'), ...onPath('python3'),
    ])
    if (!(office && ppm) && !python) return { ok: false, error: missing }

    const start = Date.now()
    await mkdir(cache, { recursive: true })
    const stage = await mkdtemp(join(cache, '.render-'))
    const backup = join(cache, '.old-' + randomUUID())
    try {
      let renderer
      if (office && ppm) {
        const input = join(stage, 'deck' + (file.match(/\.[^.]+$/)?.[0] || '.pptx'))
        try {
          await copyFile(file, input)
          await libreOffice(input, stage, office, ppm)
          renderer = 'LibreOffice'
        } catch {
          return { ok: false, error: 'LibreOffice 未能生成预览。请先用 LibreOffice 打开稿件，另存为 PPTX 后重试。' }
        } finally { await rm(input, { force: true }) }
      } else {
        try {
          const task = comQueue.then(() => run(python, [process.env.SPPS_RENDERER || bundledCom, file, stage, '--force']))
          comQueue = task.catch(() => {})
          await task
          renderer = 'PowerPoint'
        } catch {
          return { ok: false, error: 'PowerPoint 未能生成预览。请确认能用桌面版 PowerPoint 打开稿件，并为插件使用的 Python 安装 pywin32。也可安装 LibreOffice 和 Poppler。' }
        }
      }
      const slides = (await readdir(stage)).filter(name => /^p\d{2,3}\.png$/.test(name)).length
      if (!slides || slides > 999) return { ok: false, error: '未生成可显示的页面。请检查稿件是否能打开，且页数在 1–999 页之间。' }
      for (let i = 1; i <= slides; i += 1) {
        if (!(await stat(join(stage, 'p' + String(i).padStart(2, '0') + '.png'))).size) {
          return { ok: false, error: '预览页面不完整，请重试。' }
        }
      }
      await writeFile(join(stage, 'manifest.json'), JSON.stringify({ slides }))
      const moved = await rename(target, backup).then(() => true, error => {
        if (error.code === 'ENOENT') return false
        throw error
      })
      try { await rename(stage, target) } catch (error) {
        if (moved) await rename(backup, target)
        throw error
      }
      if (moved) await rm(backup, { recursive: true, force: true }).catch(() => {})
      return { ok: true, slides, key, renderer, elapsed: (Date.now() - start) / 1000 }
    } finally { await rm(stage, { recursive: true, force: true }).catch(() => {}) }
  }

  return (file, metadata, force) => {
    const key = previewKey(file, metadata)
    if (!pending.has(key)) {
      pending.set(key, render(file, key, force).finally(() => pending.delete(key)))
    }
    return pending.get(key)
  }
}
