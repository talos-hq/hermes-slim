import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { afterEach, describe, expect, it, vi } from 'vitest'

vi.mock('node:child_process', () => ({
  execFileSync: vi.fn(),
}))

const { execFileSync } = await import('node:child_process')
const { buildCommandScreenshotMonitor } = await import('./build-command-screenshot-monitor.mjs')
const { macosDeveloperToolsAvailable } = await import('./macos-sysroot.mjs')

afterEach(() => {
  vi.mocked(execFileSync).mockReset()
})

// The helper shells out to xcrun; pin the argv contract (not the toolchain),
// so a non-macOS CI host still proves what the macOS build will run.
describe('buildCommandScreenshotMonitor argv', () => {
  it('uses the paired sysroot or delegates SDK selection to xcrun', () => {
    for (const sysroot of ['/Developer/SDKs/MacOSX.sdk', null]) {
      const distDir = fs.mkdtempSync(path.join(os.tmpdir(), 'csm-argv-'))
      const staging = path.resolve(distDir, `native/command-screenshot-monitor.${process.pid}.tmp/command-screenshot-monitor`)
      fs.mkdirSync(path.dirname(staging), { recursive: true })
      fs.writeFileSync(staging, 'staged')

      try {
        const out = buildCommandScreenshotMonitor({ distDir, platform: 'darwin', sysroot })
        const [cmd, argv] = vi.mocked(execFileSync).mock.lastCall
        expect(cmd).toBe('xcrun')
        expect(argv.slice(0, 3)).toEqual(sysroot
          ? ['clang', '-isysroot', sysroot]
          : ['--sdk', 'macosx', 'clang'])
        expect(out).toBe(path.resolve(distDir, 'native/command-screenshot-monitor'))
      } finally {
        fs.rmSync(distDir, { recursive: true, force: true })
      }
    }
  })

  it('never launches xcrun without developer tools, whose stub opens an install dialog', () => {
    const developerDir = fs.mkdtempSync(path.join(os.tmpdir(), 'csm-no-clt-'))
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    vi.stubEnv('DEVELOPER_DIR', developerDir)

    try {
      expect(buildCommandScreenshotMonitor({ distDir: path.join(developerDir, 'dist'), platform: 'darwin' })).toBeNull()
      expect(execFileSync).not.toHaveBeenCalled()
      expect(warn.mock.lastCall[0]).toContain('Command Line Tools')
      fs.mkdirSync(path.join(developerDir, 'usr/bin'), { recursive: true })
      fs.writeFileSync(path.join(developerDir, 'usr/bin/git'), '')
      expect(macosDeveloperToolsAvailable()).toBe(true)
    } finally {
      vi.unstubAllEnvs()
      warn.mockRestore()
      fs.rmSync(developerDir, { recursive: true, force: true })
    }
  })

  it('stages the helper Hermes Slim ships compiled instead of compiling it', () => {
    const source = fs.mkdtempSync(path.join(os.tmpdir(), 'csm-prebuilt-'))
    const prebuilt = path.join(source, 'apps/desktop/electron/native/prebuilt')
    fs.mkdirSync(prebuilt, { recursive: true })
    fs.writeFileSync(path.join(prebuilt, 'command-screenshot-monitor'), 'compiled')

    try {
      const out = buildCommandScreenshotMonitor({ source, platform: 'darwin' })
      expect(fs.readFileSync(out, 'utf8')).toBe('compiled')
      expect(execFileSync).not.toHaveBeenCalled()
    } finally {
      fs.rmSync(source, { recursive: true, force: true })
    }
  })

  it('is a no-op off macOS', () => {
    const distDir = path.join(os.tmpdir(), 'csm-never')

    expect(buildCommandScreenshotMonitor({ distDir, platform: 'linux' })).toBeNull()
    expect(execFileSync).not.toHaveBeenCalled()
  })
})
