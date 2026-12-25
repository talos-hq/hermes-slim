---
sidebar_position: 5
---

# Connecting Desktop to Many Hermes Instances

:::caution Removed with the Electron app
The machine registry (Settings → Machines: saved remote, SSH and Hermes Cloud connections kept open side by side) was a feature of the Electron desktop app, which has been removed. The native [Hermes Desktop](./desktop.md) app attaches to the gateway of the machine it runs on.
:::

## What works today

- **This machine.** `hermes desktop` attaches to the local gateway. Pick the agent with the global `--profile` flag.
- **One other gateway, once.** Set `HERMES_DESKTOP_GATEWAY_URL` and `HERMES_DESKTOP_GATEWAY_TICKET` before launch. See [Connecting to a remote backend](./desktop.md#connecting-to-a-remote-backend).
- **Another machine.** Run Hermes there and reach it over SSH with the CLI or the [TUI](./tui.md), or through a [messaging platform](./messaging/index.md).

Hosting several gateways on one machine is unchanged: see [Running Many Gateways at Once](./multi-profile-gateways.md).

## The machine registry {#the-gateway-registry}

Not available in the native app. Connection records the Electron app saved are left on disk and are not read.
