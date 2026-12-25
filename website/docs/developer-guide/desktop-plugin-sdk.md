---
sidebar_label: "Desktop Plugin SDK"
title: "Desktop Plugin SDK (removed)"
description: "The JavaScript plugin SDK of the Electron desktop app was removed with that app. What replaced it, and what a plugin can still extend."
---

# Desktop Plugin SDK

:::caution Removed with the Electron app
`@hermes/plugin-sdk` let a single ESM file add panes, pages, sidebar entries, status-bar items, palette commands, keybinds and themes to the Electron desktop app. That app has been removed, and the native [Hermes Desktop](../user-guide/desktop.md) app (Rust, `apps/desktop-native`) does not load JavaScript. A `plugin.js` is no longer executed anywhere.
:::

## What a plugin can still extend

Everything on the agent side is unchanged: tools, hooks, slash commands, memory and context providers, platforms and dashboard pages. Start at the [plugin guide](./plugins/index.md).

## Panes

There is no plugin pane API in the native app. A page of the native app is Rust code in the app itself; `apps/desktop-native/README.md` (§ Adding a page) describes the two files and two table rows it takes.

## Kanban card badges

Card badges were drawn by the Electron renderer and have no replacement yet.

## Developing a unified package

A package that carries both a Python half and a desktop half still installs: `hermes plugins install` records the desktop half and the gateway still lists it, but no app loads it. Ship the Python half on its own until the native app grows an extension point.
