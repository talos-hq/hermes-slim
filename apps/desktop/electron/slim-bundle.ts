import { existsSync, realpathSync, statSync } from 'node:fs'
import path from 'node:path'

function fileExists(candidate: string): boolean {
  try {
    return statSync(candidate).isFile()
  } catch {
    return false
  }
}

/** Resolve `<bundle>/app` from a Hermes Slim launcher (`<bundle>/bin/hermes(.cmd)` or symlink to it). */
export function slimAppRootFromLauncher(launcher: string | undefined): string | null {
  if (!launcher || !launcher.trim()) {
    return null
  }

  try {
    const resolved: string = existsSync(launcher) ? realpathSync(launcher) : path.resolve(launcher)

    if (path.basename(path.dirname(resolved)) !== 'bin') {
      return null
    }

    const bundleRoot: string = path.dirname(path.dirname(resolved))
    const appRoot: string = path.join(bundleRoot, 'app')

    if (
      existsSync(path.join(appRoot, 'hermes_cli', 'main.py')) &&
      (existsSync(path.join(bundleRoot, 'BUNDLE.json')) || existsSync(path.join(appRoot, 'install-stamp.json')))
    ) {
      return appRoot
    }
  } catch {
    return null
  }

  return null
}

/** Sibling launcher for a Hermes Slim bundle (`<bundle>/app` beside `<bundle>/bin/hermes`). */
export function slimBundleLauncherForAppRoot(
  updateRoot: string,
  isWindows: boolean = process.platform === 'win32'
): string | null {
  if (path.basename(updateRoot) !== 'app') {
    return null
  }

  const bundleRoot: string = path.dirname(updateRoot)

  if (!existsSync(path.join(bundleRoot, 'BUNDLE.json')) && !existsSync(path.join(updateRoot, 'install-stamp.json'))) {
    return null
  }

  const names: string[] = isWindows ? ['hermes.cmd', 'hermes.exe'] : ['hermes']

  return names.map(name => path.join(bundleRoot, 'bin', name)).find(fileExists) ?? null
}

/**
 * When a packaged Desktop executable runs directly from inside a Hermes Slim
 * bundle (`<bundle>/app/apps/desktop/release/...`), return its enclosing Slim
 * bundle's launcher and app root so direct OS launches bind to that bundle
 * instead of falling through to a stale checkout or bootstrap.
 */
export function enclosingSlimBundle(
  execPath: string,
  isWindows: boolean = process.platform === 'win32'
): { launcher: string; root: string } | null {
  if (!execPath) {
    return null
  }

  let current: string = path.dirname(path.resolve(execPath))

  for (let depth = 0; depth < 10; depth += 1) {
    const appRoot: string = path.join(current, 'app')

    const launcher: string | null = existsSync(path.join(appRoot, 'hermes_cli', 'main.py'))
      ? slimBundleLauncherForAppRoot(appRoot, isWindows)
      : null

    if (launcher) {
      return { launcher, root: appRoot }
    }

    const parent: string = path.dirname(current)

    if (parent === current) {
      break
    }

    current = parent
  }

  return null
}

export interface EnclosingSlimBackend {
  kind: 'command'
  label: string
  command: string
  args: string[]
  env: NodeJS.ProcessEnv
  bootstrap: false
  shell: boolean
  local: 'installed'
  root: string
}

/** Backend contract for a packaged Desktop running from inside a Hermes Slim bundle. */
export function resolveEnclosingSlimBackend(opts: {
  isPackaged: boolean
  execPath: string
  isWindows: boolean
  backendArgs: string[]
  isCommandScript: (cmd: string) => boolean
}): EnclosingSlimBackend | null {
  if (!opts.isPackaged) {
    return null
  }

  const slimBundle = enclosingSlimBundle(opts.execPath, opts.isWindows)

  if (!slimBundle) {
    return null
  }

  return {
    label: `Hermes Slim bundle at ${slimBundle.root}`,
    command: slimBundle.launcher,
    args: opts.backendArgs,
    bootstrap: false,
    env: {},
    kind: 'command',
    shell: opts.isCommandScript(slimBundle.launcher),
    local: 'installed',
    root: slimBundle.root
  }
}

/** Resolve the install root for version/skew/update queries, preferring a Slim bundle over ACTIVE_HERMES_ROOT. */
export function resolveSlimAwareUpdateRoot(opts: {
  env: NodeJS.ProcessEnv
  isPackaged: boolean
  execPath: string
  isWindows: boolean
  sourceRepoRoot: string
  activeHermesRoot: string
  isHermesSourceRoot: (root: string) => boolean
  isGitCheckout: (root: string) => boolean
}): string {
  if (opts.env.HERMES_DESKTOP_HERMES_ROOT) {
    return path.resolve(opts.env.HERMES_DESKTOP_HERMES_ROOT)
  }

  const slimRoot: string | null =
    slimAppRootFromLauncher(opts.env.HERMES_DESKTOP_HERMES) ??
    (opts.isPackaged ? enclosingSlimBundle(opts.execPath, opts.isWindows)?.root ?? null : null)

  if (slimRoot) {
    return slimRoot
  }

  const candidates = [
    !opts.isPackaged && opts.isHermesSourceRoot(opts.sourceRepoRoot) ? opts.sourceRepoRoot : null,
    opts.isHermesSourceRoot(opts.activeHermesRoot) ? opts.activeHermesRoot : null
  ].filter((c): c is string => Boolean(c))

  return candidates.find(opts.isGitCheckout) || candidates[0] || opts.activeHermesRoot
}
