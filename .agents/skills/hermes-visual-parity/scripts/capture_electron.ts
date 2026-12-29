import { spawn } from 'node:child_process'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'

import { chromium } from '/home/niteris/dev/talos-hq/hermes-slim/node_modules/@playwright/test'
import { startMockServer } from '/home/niteris/dev/talos-hq/hermes-slim/tests-js/scripts/mock-server'
import { writeEnvFile, writeMockProviderConfig } from '/home/niteris/dev/talos-hq/hermes-slim/tests-js/scripts/mock-provider-config'
import { resolveElectronBinary } from '/home/niteris/dev/talos-hq/hermes-slim/apps/desktop/e2e/electron-binary'
import { stopSandboxGatewayDaemons } from '/home/niteris/dev/talos-hq/hermes-slim/apps/desktop/e2e/run-tmp-reaper'
import { DISCOVERY_SPLASHES_SEEN, seedUiPreferences } from '/home/niteris/dev/talos-hq/hermes-slim/apps/desktop/e2e/ui-preferences-seed'

const REPO_ROOT = '/home/niteris/dev/talos-hq/hermes-slim'
const DESKTOP_ROOT = path.join(REPO_ROOT, 'apps/desktop')
const OUT_DIR = process.argv[2] || '/home/niteris/.gemini/antigravity-cli/brain/ea485a50-d2e9-425c-9052-d3e6af08bda5/scratch/electron_ref'
fs.mkdirSync(OUT_DIR, { recursive: true })

const WIDTH = 1280
const HEIGHT = 800

function startXvfb(): Promise<{ display: string; stop: () => void }> {
  return new Promise((resolve, reject) => {
    const proc = spawn('Xvfb', ['-displayfd', '1', '-screen', '0', '1400x1000x24', '-nolisten', 'tcp'], {
      stdio: ['ignore', 'pipe', 'pipe'],
    })
    let buf = ''
    proc.stdout.on('data', (chunk: Buffer) => {
      buf += chunk.toString('utf8')
      const nl = buf.indexOf('\n')
      if (nl !== -1) {
        const num = buf.slice(0, nl).trim()
        resolve({
          display: `:${num}`,
          stop: () => { try { proc.kill('SIGTERM') } catch {} },
        })
      }
    })
    proc.on('error', reject)
    proc.on('exit', (code) => reject(new Error(`Xvfb exited early with ${code}`)))
  })
}

const DOM_DUMP_EXPR = `(() => {
  const html = document.documentElement;
  const body = document.body;
  const cs = (el) => {
    if (!el) return null;
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return {
      tag: el.tagName,
      cls: (el.className || '').toString().slice(0, 140),
      slot: el.getAttribute('data-slot') || el.getAttribute('data-testid') || '',
      rect: { x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height) },
      bg: s.backgroundColor,
      color: s.color,
      border: s.borderColor,
      radius: s.borderRadius,
      font: s.fontWeight + ' ' + s.fontSize + ' ' + s.fontFamily.slice(0, 60),
      padding: s.padding,
    };
  };
  const buttons = Array.from(document.querySelectorAll('button, [role="tab"], [role="button"], a')).slice(0, 120).map(el => {
    const r = el.getBoundingClientRect();
    return {
      text: (el.textContent || '').trim().replace(/\\s+/g, ' ').slice(0, 60),
      aria: el.getAttribute('aria-label') || '',
      title: el.getAttribute('title') || '',
      rect: [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)],
    };
  }).filter(b => b.rect[2] > 0 && b.rect[3] > 0);
  const landmarks = Array.from(document.querySelectorAll('aside, header, footer, main, nav, [data-slot]')).slice(0, 80).map(cs).filter(Boolean);
  const headings = Array.from(document.querySelectorAll('h1, h2, h3')).slice(0, 25).map(el => ({
    tag: el.tagName,
    text: (el.textContent || '').trim().slice(0, 80),
    ...cs(el),
  }));
  return {
    htmlClass: html.className,
    htmlAttrs: Object.fromEntries(Array.from(html.attributes).map(a => [a.name, a.value])),
    bodyBg: getComputedStyle(body).backgroundColor,
    bodyColor: getComputedStyle(body).color,
    bodyFont: getComputedStyle(body).fontFamily,
    viewport: { w: window.innerWidth, h: window.innerHeight },
    landmarks,
    headings,
    buttons,
  };
})()`

const COMPOSER_READY_EXPR = `(() => {
  const root = document.querySelector('[data-slot="composer-root"]');
  if (!root) return false;
  const r = root.getBoundingClientRect();
  if (r.width < 120 || r.height < 30) return false;
  const cx = r.left + r.width / 2;
  const cy = r.top + r.height / 2;
  const hit = document.elementFromPoint(cx, cy);
  if (!hit) return false;
  return hit === root || root.contains(hit);
})()`

async function snap(page: any, name: string) {
  await page.waitForTimeout(450)
  await page.screenshot({ path: path.join(OUT_DIR, `${name}.png`), animations: 'disabled', caret: 'hide' })
  const info = await page.evaluate(DOM_DUMP_EXPR)
  fs.writeFileSync(path.join(OUT_DIR, `${name}.dom.json`), JSON.stringify(info, null, 2))
  console.log(`[capture] saved ${name}.png (${info.viewport.w}x${info.viewport.h}, ${info.buttons.length} buttons, headings=${info.headings.map((h: any) => h.text).slice(0, 4).join(' | ')})`)
  return info
}

function buildSandboxEnv(display: string, fakeHome: string, hermesHome: string, userDataDir: string): Record<string, string> {
  const env: Record<string, string> = {}
  const blocked = (k: string) =>
    k.startsWith('HERMES_') || k.endsWith('_API_KEY') || k.endsWith('_TOKEN') || k.endsWith('_SECRET')
  for (const [k, v] of Object.entries(process.env)) {
    if (v && !blocked(k)) env[k] = v
  }
  Object.assign(env, {
    DISPLAY: display,
    HOME: fakeHome,
    SHELL: '/bin/sh',
    HERMES_HOME: hermesHome,
    HERMES_DESKTOP_USER_DATA_DIR: userDataDir,
    HERMES_DESKTOP_IGNORE_EXISTING: '1',
    HERMES_DESKTOP_ISOLATED_BACKEND: '1',
    HERMES_DESKTOP_HERMES_ROOT: REPO_ROOT,
    HERMES_DESKTOP_APP_NAME: `HermesRef-${Date.now()}`,
    HERMES_DESKTOP_SKIP_QUIT_CONFIRM: '1',
    HERMES_DESKTOP_SKIP_PROTOCOL_REGISTRATION: '1',
    ELECTRON_OZONE_PLATFORM_HINT: 'x11',
  })
  if (process.env.HERMES_DESKTOP_PYTHON) {
    env.HERMES_DESKTOP_PYTHON = process.env.HERMES_DESKTOP_PYTHON
  }
  delete env.WAYLAND_DISPLAY
  return env
}

async function waitForPageWs(wsUrls: string[], log: (msg: string) => void): Promise<string> {
  const deadline = Date.now() + 15_000
  while (Date.now() < deadline) {
    for (const ws of [...wsUrls].reverse()) {
      const port = new URL(ws).port
      try {
        const resp = await fetch(`http://127.0.0.1:${port}/json/list`, { signal: AbortSignal.timeout(1000) })
        const list = (await resp.json()) as Array<{ type: string; url: string }>
        log(`port ${port} targets: ${JSON.stringify(list.map(t => [t.type, t.url.slice(0, 60)]))}`)
        if (list.some(t => t.type === 'page' && t.url && !t.url.startsWith('devtools://'))) {
          return ws
        }
      } catch (e: any) {
        log(`port ${port} fetch err: ${e?.message || e}`)
      }
    }
    await new Promise(r => setTimeout(r, 400))
  }
  throw new Error(`No page target found within 15s; saw wsUrls=${JSON.stringify(wsUrls)}`)
}

async function waitForComposerReady(page: any, log: (msg: string) => void) {
  log('CDP connected; waiting up to 80s for [data-slot="composer-root"] hit-test...')
  const readyOk = await page
    .waitForFunction(COMPOSER_READY_EXPR, undefined, { timeout: 80_000 })
    .then(() => true)
    .catch(() => false)
  if (!readyOk) {
    await snap(page, 'landing-diag')
    throw new Error('Composer not ready within 80s — see landing-diag.png')
  }
  await page.waitForTimeout(1500)
}

async function captureRailPages(page: any) {
  const navItems: Array<[string, string]> = [
    ['Agents', 'profiles'],
    ['Connections', 'messaging'],
    ['Hermes Market', 'capabilities'],
    ['Library', 'memory'],
    ['Routines', 'cron'],
    ['Settings', 'settings'],
  ]
  for (const [aria, slug] of navItems) {
    const btn = page.locator(`button[aria-label="${aria}"]`).first()
    if ((await btn.count()) === 0) {
      console.log(`[capture] nav button missing: ${aria}`)
      continue
    }
    await btn.click()
    if (slug === 'messaging') {
      await page.waitForTimeout(500)
      const msgTab = page.locator('[role="tab"]:has-text("Messaging"), button:has-text("Messaging")').first()
      if ((await msgTab.count()) > 0) {
        await msgTab.click()
        await page.waitForTimeout(700)
      }
    }
    await snap(page, slug)
  }
}

async function captureSurfaces(page: any) {
  await snap(page, 'landing')

  const input = page
    .locator('[data-slot="composer-root"] textarea, [data-slot="composer-root"] [contenteditable="true"]')
    .first()
  await input.click()
  await page.keyboard.type('Summarize the onboarding funnel and show a quick SQL query.')
  await page.keyboard.press('Enter')
  await page
    .waitForFunction(
      `document.querySelectorAll('[data-message-id][data-role="assistant"]').length > 0 && !document.querySelector('[data-slot="composer-root"] button[aria-label="Stop"]')`,
      undefined,
      { timeout: 15_000 },
    )
    .catch(() => console.log('[capture] assistant reply wait timed out (15s), snapping anyway'))
  await page.waitForTimeout(1000)
  await snap(page, 'conversation')

  const modelBtn = page.locator('button[aria-label="Open model picker"]').first()
  if ((await modelBtn.count()) > 0) {
    await modelBtn.click()
    await snap(page, 'models')
    await page.keyboard.press('Escape')
    await page.waitForTimeout(300)
  }

  await captureRailPages(page)

  const darkBtn = page.locator('button:has-text("Dark")').first()
  if ((await darkBtn.count()) > 0) {
    await darkBtn.click()
    await page.waitForTimeout(400)
    await snap(page, 'settings-dark')
    const chatsBtn = page.locator('button[aria-label="Chats"]').first()
    if ((await chatsBtn.count()) > 0) {
      await chatsBtn.click()
      await snap(page, 'conversation-dark')
    }
  }
}

async function main() {
  const t0 = Date.now()
  const log = (msg: string) => console.log(`[capture +${((Date.now() - t0) / 1000).toFixed(1)}s] ${msg}`)
  const xvfb = await startXvfb()
  log(`Xvfb ready on ${xvfb.display}`)
  let proc: any = null
  let browser: any = null
  const mock = await startMockServer()
  const root = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), 'hermes-electron-ref-')))
  const fakeHome = path.join(root, 'Home')
  const hermesHome = path.join(fakeHome, '.hermes')
  const userDataDir = path.join(root, 'electron-user-data')

  const cleanup = () => {
    try { if (proc?.pid) process.kill(-proc.pid, 'SIGKILL') } catch {}
    try { if (proc) proc.kill('SIGKILL') } catch {}
    try { stopSandboxGatewayDaemons(root, hermesHome) } catch {}
    try { xvfb.stop() } catch {}
    try { fs.rmSync(root, { recursive: true, force: true }) } catch {}
  }
  const watchdog = setTimeout(() => {
    console.error('[capture] HARD WATCHDOG TIMEOUT (140s) — cleaning up & exiting')
    cleanup()
    process.exit(2)
  }, 140_000)
  watchdog.unref()
  process.on('SIGTERM', () => { cleanup(); process.exit(143) })
  process.on('SIGINT', () => { cleanup(); process.exit(130) })

  for (const dir of [fakeHome, hermesHome, userDataDir]) fs.mkdirSync(dir, { recursive: true })
  fs.writeFileSync(path.join(userDataDir, 'window-state.json'), JSON.stringify({ x: 0, y: 0, width: WIDTH, height: HEIGHT, isMaximized: false }))
  fs.writeFileSync(path.join(userDataDir, 'zoom-state.json'), JSON.stringify({ zoomLevel: 0 }))
  writeMockProviderConfig(hermesHome, mock.url)
  writeEnvFile(hermesHome)
  seedUiPreferences(hermesHome, {
    'hermes.desktop.guidance.v1': JSON.stringify({
      firstTimeSplash: 'seen',
      renameSplash: 'not_applicable',
      usageStatsOffer: 'cleared',
    }),
  })

  try {
    const electronBin = resolveElectronBinary([DESKTOP_ROOT])
    const wsUrls: string[] = []
    proc = spawn(electronBin, [
      DESKTOP_ROOT,
      '--remote-debugging-port=0',
      '--ozone-platform=x11',
      '--disable-gpu',
      '--no-sandbox',
    ], {
      cwd: DESKTOP_ROOT,
      env: buildSandboxEnv(xvfb.display, fakeHome, hermesHome, userDataDir),
      detached: true,
      stdio: ['ignore', 'pipe', 'pipe'],
    })

    const onChunk = (prefix: string) => (chunk: Buffer) => {
      for (const line of chunk.toString('utf8').split('\n')) {
        if (line.trim()) console.log(`[el:${prefix}] ${line.slice(0, 220)}`)
        const m = line.match(/DevTools listening on (ws:\/\/\S+)/)
        if (m) wsUrls.push(m[1])
      }
    }
    proc.stdout.on('data', onChunk('out'))
    proc.stderr.on('data', onChunk('err'))

    const targetWs = await waitForPageWs(wsUrls, log)
    log(`connecting CDP to ${targetWs}`)
    browser = await chromium.connectOverCDP(targetWs, { timeout: 10_000 })
    const page = browser.contexts()[0]?.pages()[0]
    if (!page) throw new Error('Connected CDP but no page')
    await waitForComposerReady(page, log)
    await captureSurfaces(page)
    console.log('[capture] DONE')
  } finally {
    if (browser) await browser.close().catch(() => {})
    if (proc) { try { proc.kill('SIGTERM') } catch {} }
    await mock.close().catch(() => {})
    stopSandboxGatewayDaemons(root, hermesHome)
    try { fs.rmSync(root, { recursive: true, force: true }) } catch {}
    xvfb.stop()
  }
}

main().catch((err) => {
  console.error(err)
  process.exit(1)
})
