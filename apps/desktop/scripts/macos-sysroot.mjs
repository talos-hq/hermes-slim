// Build-time only: resolves the macOS SDK the native helpers compile against.
import { execFileSync } from 'node:child_process'
import { chmodSync, copyFileSync, existsSync, mkdirSync } from 'node:fs'
import { dirname, resolve } from 'node:path'

// Every rung below is a read: a failing tool or a missing directory falls to
// the next rung instead of failing the build.
/** @param {string} file @param {string[]} args @param {NodeJS.ProcessEnv} env @returns {string} */
const read = (file, args, env) => {
  try {
    return execFileSync(file, args, { encoding: 'utf8', env, stdio: 'pipe' }).trim()
  } catch {
    return ''
  }
}

// Without Xcode or the Command Line Tools, /usr/bin/xcrun, git and friends are stubs whose launch
// opens Apple's "install developer tools" dialog. xcode-select is a real binary, so it is the safe
// way to ask first. A developer directory left empty by a macOS upgrade does not count; every real
// one ships git. Mirrors hermes_platform/resolver/git.py.
export function macosDeveloperToolsAvailable(env = process.env) {
  const developerDir = env.DEVELOPER_DIR?.trim() || read('/usr/bin/xcode-select', ['-p'], env)
  return Boolean(developerDir) && ['', 'Contents/Developer'].some(sub => existsSync(resolve(developerDir, sub, 'usr/bin/git')))
}

// Hermes Slim ships the native helpers compiled (slim/build_bundle.py stage_desktop_helpers), so a
// Mac without developer tools still gets every desktop feature. Source checkouts have none.
/** @param {string} source @param {string} name @param {string} output @returns {string | null} */
export function stagePrebuiltHelper(source, name, output) {
  const prebuilt = resolve(source, 'apps/desktop/electron/native/prebuilt', name)
  if (!existsSync(prebuilt)) return null
  mkdirSync(dirname(output), { recursive: true })
  copyFileSync(prebuilt, output)
  chmodSync(output, 0o755)
  console.log(`staged prebuilt ${output}`)
  return output
}

// Every macOS SDK carries SDKSettings.plist; xcrun accepts any existing
// directory as an SDK path, so existence alone does not prove one.
/** @param {string} path @returns {boolean} */
const isSdk = path => Boolean(path) && existsSync(resolve(path, 'SDKSettings.plist'))

// The installed SDK an explicit SDKROOT names, or null. SDKROOT accepts SDK
// names as well as paths; clang's -isysroot only accepts paths, so both forms
// go through xcrun.
/** @param {string} sdkroot @param {NodeJS.ProcessEnv} env @returns {string | null} */
function explicitSysroot(sdkroot, env) {
  const path = read('xcrun', ['--sdk', sdkroot, '--show-sdk-path'], env)
  return isSdk(path) ? path : null
}

// The MacOSX.sdk alias of the active developer directory (Command Line Tools
// layout first, then Xcode's), or null when the toolchain has neither.
/** @param {NodeJS.ProcessEnv} env @returns {string | null} */
function developerSysroot(env) {
  const developerDir = read('xcode-select', ['-p'], env)
  if (!developerDir) return null
  return [
    resolve(developerDir, 'SDKs/MacOSX.sdk'),
    resolve(developerDir, 'Platforms/MacOSX.platform/Developer/SDKs/MacOSX.sdk'),
  ].find(isSdk) ?? null
}

// `--sdk macosx` can select a newer SDK than the linker understands (#113708).
// Prefer the active toolchain's MacOSX.sdk alias unless the caller pins an SDK.
// A stale SDKROOT never fails the build: it is reported, then ignored, which
// matches what `xcrun --sdk macosx` did with it before this resolver existed.
export function macosSysroot(env = process.env) {
  if (env.SDKROOT) {
    const explicit = explicitSysroot(env.SDKROOT, env)
    if (explicit) return explicit
    console.warn(`[macos-sysroot] SDKROOT=${env.SDKROOT} is not an installed SDK; using the active toolchain's default`)
  }
  return developerSysroot(env)
}

// Preserve xcrun's previous selection when no rung produced a sysroot.
// `--sdk` must precede the tool name or xcrun passes it to clang.
/** @param {string | null} sysroot @returns {string[]} */
export function xcrunClangArgv(sysroot) {
  return sysroot ? ['clang', '-isysroot', sysroot] : ['--sdk', 'macosx', 'clang']
}
