/**
 * Immich Photo of the Day — status bar chip with click-to-open popover.
 *
 * Backend: ~/.hermes/plugins/immich-photo-day/dashboard/plugin_api.py
 * on the Hermes server (nitro). The chip calls ctx.rest('/pick') which
 * proxies /api/plugins/immich-photo-day/pick — no CORS, no key in the app.
 *
 * Install on the machine running the Hermes desktop app (doom):
 *   <hermes home>/plugins/immich-photo-day/desktop/plugin.js
 * then "Reload desktop plugins" from the command palette (Ctrl+K).
 *
 * Click opens an attached POPOVER (same surface as the context-meter
 * panel) instead of a modal dialog — small panel, never blocks the app.
 */

import {
  Button,
  Popover,
  PopoverContent,
  PopoverTrigger,
  Tip,
  haptic,
  host,
  useQuery
} from '@hermes/plugin-sdk'
import { jsx, jsxs } from 'react/jsx-runtime'
import { useState } from 'react'

const ID = 'immich-photo-day'

function PhotoChip({ ctx }) {
  // force=1 re-picks immediately; the backend caches per date otherwise.
  const [force, setForce] = useState(0)
  const [open, setOpen] = useState(false)
  const q = useQuery({
    queryKey: [ctx.source, 'photo', force],
    queryFn: () => ctx.rest(force ? '/pick?force=1' : '/pick'),
    staleTime: 30 * 60 * 1000
  })

  const asset = q.data && q.data.asset

  const reroll = () => {
    haptic('tap')
    setForce(f => f + 1)
  }

  const openInImmich = () => {
    if (!asset || !asset.webUrl) return
    haptic('tap')
    // The app DENIES every window.open / target=_blank (CVE-2026-70608
    // hardening), so anchor clicks are dead. Route through the preload's
    // audited hermesDesktop.openExternal bridge (http/https allowlist).
    const bridge = window.hermesDesktop
    if (bridge && typeof bridge.openExternal === 'function') {
      bridge
        .openExternal(asset.webUrl)
        .then(res => {
          if (res && res.ok === false) {
            host.notify({ kind: 'error', message: 'Could not open Immich in the browser' })
          }
        })
        .catch(() => {
          host.notify({ kind: 'error', message: 'Could not open Immich in the browser' })
        })
      return
    }
    // Fallback for an app build without the bridge.
    const a = document.createElement('a')
    a.href = asset.webUrl
    a.target = '_blank'
    a.rel = 'noreferrer'
    document.body.appendChild(a)
    a.click()
    a.remove()
  }

  const label = asset
    ? `${asset.fileName || '(unnamed)'} · ${(asset.dateTime || '').slice(0, 10)} — click: view · right-click: open in immich`
    : 'immich photo of the day'

  const chip = jsx('button', {
    type: 'button',
    className: 'inline-flex h-full items-center px-1',
    onContextMenu: e => {
      e.preventDefault()
      openInImmich()
    },
    children: jsxs('span', {
      className:
        'inline-flex h-[20px] max-w-[140px] items-center gap-1 overflow-hidden rounded-full border-(--ui-stroke-secondary) bg-(--ui-canvas-elevated) px-1.5',
      children: [
        asset && asset.thumbDataUrl
          ? jsx('img', {
              src: asset.thumbDataUrl,
              alt: '',
              className: 'block shrink-0 overflow-hidden rounded-full object-cover',
              style: {
                width: 14,
                height: 14,
                borderRadius: 999,
                objectFit: 'cover',
                display: 'block',
                flexShrink: 0
              }
            })
          : jsx('span', {
              className: 'shrink-0 text-[0.6875rem] leading-none text-(--ui-text-tertiary)',
              children: q.isLoading ? '…' : '🖼'
            }),
        jsx('span', {
          className: 'shrink-0 truncate text-[0.6875rem] leading-none text-(--ui-text-tertiary)',
          children:
            asset && asset.dateTime ? asset.dateTime.slice(5, 10).replace('-', '/') : ''
        })
      ]
    })
  })

  const panel = jsxs('div', {
    className: 'flex w-full flex-col gap-2',
    children: [
      jsx('div', {
        className: 'text-[0.6875rem] font-medium text-foreground',
        children: 'immich photo of the day'
      }),
      asset && asset.dateTime
        ? jsx('div', {
            className: 'truncate text-[0.6875rem] text-(--ui-text-tertiary)',
            children: `${asset.fileName || '(unnamed)'} · ${asset.dateTime.slice(0, 10)}`
          })
        : null,
      jsx('div', {
        className: 'rounded-md bg-(--ui-canvas-elevated)',
        children:
          asset && asset.thumbDataUrl
            ? jsx('img', {
                src: asset.thumbDataUrl,
                alt: asset.fileName || 'immich photo',
                className: 'max-h-[60vh] w-full object-contain'
              })
            : jsx('div', {
                className:
                  'flex h-40 items-center justify-center text-xs text-(--ui-text-quaternary)',
                children: q.isLoading ? 'loading…' : 'no photo'
              })
      }),
      jsxs('div', {
        className: 'flex items-center gap-1.5',
        children: [
          jsx(Button, {
            variant: 'secondary',
            size: 'sm',
            onClick: reroll,
            children: 'reroll'
          }),
          asset && asset.webUrl
            ? jsx(Button, {
                variant: 'ghost',
                size: 'sm',
                onClick: openInImmich,
                className: 'ml-auto text-(--ui-accent)',
                children: 'open in immich'
              })
            : null
        ]
      })
    ]
  })

  return jsxs(Popover, {
    open,
    onOpenChange: setOpen,
    children: [
      // Tip must sit INSIDE the Popover root with PopoverTrigger as its
      // direct child (both asChild slots chain onto the button).
      jsx(Tip, {
        label: open ? null : label,
        children: jsx(PopoverTrigger, {
          asChild: true,
          children: chip
        })
      }),
      jsx(PopoverContent, {
        side: 'top',
        align: 'end',
        // Close ONLY on an outside click (plus Escape / chip toggle).
        onOpenAutoFocus: e => e.preventDefault(),
        onFocusOutside: e => e.preventDefault(),
        'aria-label': 'Immich photo of the day',
        children: panel
      })
    ]
  })
}

export default {
  id: ID,
  name: 'Immich Photo of the Day',
  defaultEnabled: true,
  register(ctx) {
    ctx.register({
      id: 'chip',
      area: 'statusBar.right',
      order: 150,
      render: () => jsx(PhotoChip, { ctx })
    })
  }
}