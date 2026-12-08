/**
 * Context Meter + Prompt Cache — ONE compact statusbar item replacing the
 * built-in "context usage" slab ("~161k/1.3M [████░░░░░░] ~12%" as text).
 *
 *  - context chip:  [box icon][17%][layers icon][94%][card icon][$0.058]
 *    — ONE item, no pill: context percent, prompt cache percent, and the
 *    session's spend side by side. Hover shows the full readout (tokens,
 *    cache, cost), click opens the details popover (segmented
 *    per-category bar, legend, tokens, cost).
 *
 * Data: host.state.focusedUsage (same stream the core chip reads) merged
 * with the session.context_breakdown RPC when available (the atom can miss
 * context_* fields right after a resume/draft start). Cost rides the same
 * usage tick as `cost_usd` / `cost_status`; it stays hidden until the
 * backend reports spend, so an old gateway just shows less, never a wrong
 * dollar figure.
 *
 * The cache side is a traffic light, not a label: flame + green while the
 * prompt cache is live (hover/popover carry the time left), snowflake +
 * yellow once it goes cold, plain layers icon while the window is unknown.
 */
import {
  Button,
  Popover,
  PopoverContent,
  PopoverTrigger,
  Tip,
  host,
  icons,
  useValue
} from '@hermes/plugin-sdk'
import { jsx, jsxs } from 'react/jsx-runtime'
import { useEffect, useState } from 'react'

const ID = 'context-meter'

const trimmed = (s) => s.replace(/\.0$/, '')

function fmtTok(n) {
  if (!n || n < 0) return '0'
  if (n >= 1e6) return `${trimmed((n / 1e6).toFixed(1))}M`
  if (n >= 1e3) return `${trimmed((n / 1e3).toFixed(1))}k`
  return String(Math.round(n))
}

// Cents are noise on a single chat: a DeepSeek turn costs fractions of one.
// Keep 3 decimals under $1 for the chip, 4 for the panel/tooltip, and 2 above
// a dollar. Zero (fresh session) and absent (backend that does not price it)
// both render nothing rather than "$0.000".
function fmtUsd(n, digits) {
  if (typeof n !== 'number' || !Number.isFinite(n) || n < 0.0005) return ''
  return `$${n.toFixed(n >= 1 ? 2 : digits)}`
}

// Tone for the percentage text + fallback fill. Only classes that already
// exist in the app build (Tailwind scans app source, not runtime plugins):
// bg-foreground / bg-amber-500 / bg-destructive are all generated; the
// bg-(--dt-*) and bg-(--ui-muted-foreground) forms are NOT — they render
// transparent.
function toneOf(pct) {
  if (pct >= 90) return { bar: 'bg-destructive', text: 'text-destructive' }
  if (pct >= 70) return { bar: 'bg-amber-500', text: 'text-amber-600 dark:text-amber-300' }
  return { bar: 'bg-foreground', text: 'text-(--ui-text-tertiary)' }
}

// Prompt-cache window. `usage.cache_warm_until` is epoch SECONDS for when the
// cache goes cold (the same field the built-in cache chip reads); absent while
// the window is unknown. Green live, yellow cold, tertiary while unknown —
// the same classes the built-in chip uses, so they exist in the shipped CSS.
const CACHE_LIVE_TONE = 'text-emerald-600 dark:text-emerald-400'
const CACHE_COLD_TONE = 'text-amber-600 dark:text-amber-400'

function cacheLiveOf(warmUntil, nowMs) {
  return typeof warmUntil === 'number' && Number.isFinite(warmUntil) ? nowMs < warmUntil * 1000 : undefined
}

// `29m`, `1h 5m`, `<1m` — whole minutes so a re-render is needed once a minute.
function cacheTimeLeft(warmUntil, nowMs) {
  const remaining = Math.floor(warmUntil - nowMs / 1000)
  if (remaining < 60) return '<1m'
  const minutes = Math.floor(remaining / 60) % 60
  const hours = Math.floor(remaining / 3600)
  return hours ? (minutes ? `${hours}h ${minutes}m` : `${hours}h`) : `${minutes}m`
}

// When the countdown next changes (ms epoch), so the chip ticks on its own.
function cacheNextChangeMs(warmUntil, nowMs) {
  return (warmUntil - 60 * Math.floor(Math.max(0, warmUntil - nowMs / 1000) / 60)) * 1000
}

function ContextChip({ ctx }) {
  const usage = useValue(host.state.focusedUsage)
  const sessionId = useValue(host.state.focusedSessionId)
  const busy = useValue(host.state.busy)
  const [open, setOpen] = useState(false)
  const [breakdown, setBreakdown] = useState(null)
  const [lastTurn, setLastTurn] = useState(busy)
  const [lastSession, setLastSession] = useState(sessionId)
  const [clock, setClock] = useState(() => Date.now())

  // Measured per-category breakdown (same RPC the built-in panel uses).
  // Refetched on session change, turn end, and panel open. Gracefully
  // absent when the gateway cannot answer.
  useEffect(() => {
    if (!sessionId || lastSession !== sessionId) {
      setLastSession(sessionId)
      setBreakdown(null)
    }
    const turnEnded = busy === false && lastTurn === true
    setLastTurn(busy)
    if (!sessionId || !(turnEnded || open)) return
    let dead = false
    void host
      .request('session.context_breakdown', { session_id: sessionId })
      .then((b) => {
        if (!dead && b && b.categories) setBreakdown(b)
      })
      .catch(() => {})
    return () => {
      dead = true
    }
  }, [sessionId, busy, open, lastTurn, lastSession])

  // Merge like the built-in gauge: breakdown numbers win over the atom.
  const b = breakdown
  const contextMax = (b && b.context_max) || (usage && usage.context_max)
  const hasWindow = Number.isFinite(contextMax) && contextMax > 0
  const used = (b && b.context_used) || (usage ? usage.context_used || 0 : 0)
  const rawPct = b && b.context_percent != null
    ? b.context_percent
    : (usage && usage.context_percent != null ? usage.context_percent : 0)
  const pct = Math.max(0, Math.min(100, Math.round(rawPct)))
  const estimated = b && b.context_estimated != null
    ? b.context_estimated
    : Boolean(usage && usage.context_estimated)
  const tone = toneOf(pct)

  const pctText = hasWindow ? `${estimated ? '~' : ''}${pct}%` : '—'
  const tokensText = hasWindow ? `${estimated ? '~' : ''}${fmtTok(used)}/${fmtTok(contextMax)}` : ''
  const cachePct = usage && usage.cache_hit_pct
  const cacheText = Number.isFinite(cachePct) && cachePct > 0 ? `${Math.round(cachePct)}%` : ''

  // Session spend, straight off the usage tick the gateway publishes from the
  // same per-session counter state.db stores. `estimated` means the pricing
  // table did the math (not a provider invoice), so the panel says so.
  const costUsd = usage && typeof usage.cost_usd === 'number' && Number.isFinite(usage.cost_usd)
    ? usage.cost_usd
    : undefined
  const costStatus = (usage && usage.cost_status) || ''
  const costChip = fmtUsd(costUsd, 3)
  const costFine = fmtUsd(costUsd, 4)
  const costSuffix = costStatus === 'estimated' ? ' est' : ''

  // Prompt cache traffic light. The deadline comes from the same usage tick as
  // the hit rate; the clock re-checks at the next whole minute and at the
  // deadline, so the chip flips to cold on time with no polling.
  const warmUntil = usage && Number.isFinite(usage.cache_warm_until) ? usage.cache_warm_until : undefined
  // A moved deadline re-judges against the time now, never a clock that stood
  // still while the cache window was unknown (same rule as the built-in chip).
  const [warmSeen, setWarmSeen] = useState(warmUntil)
  if (warmSeen !== warmUntil) {
    setWarmSeen(warmUntil)
    setClock(Date.now())
  }
  const cacheLive = cacheLiveOf(warmUntil, clock)
  useEffect(() => {
    if (cacheLive !== true || warmUntil === undefined) return
    const id = setTimeout(
      () => setClock(Date.now()),
      Math.max(0, cacheNextChangeMs(warmUntil, Date.now()) - Date.now()) + 50
    )
    return () => clearTimeout(id)
  }, [cacheLive, clock, warmUntil])
  const cacheTone = cacheLive === true ? CACHE_LIVE_TONE : cacheLive === false ? CACHE_COLD_TONE : ''
  const cacheState = cacheLive === true
    ? `live · ${cacheTimeLeft(warmUntil, clock)}`
    : cacheLive === false
      ? 'cold'
      : ''

  // Hover shows the numbers + the prompt cache's hit rate and live/cold state;
  // suppressed while the details panel is open so the two surfaces never fight.
  const contextPart = hasWindow
    ? `Context ${pctText}${tokensText ? ` · ${tokensText}` : ''}`
    : 'Context —'
  const cachePart = cacheText || cacheState
    ? ` · cache ${cacheText || '—'}${cacheState ? ` ${cacheState}` : ''}`
    : ''
  const costPart = costFine ? ` · cost ${costFine}${costSuffix}` : ''
  const tipText = `${contextPart}${cachePart}${costPart}`

  const cats = (b && b.categories) || []
  const hasCats = cats.length > 0
  const catTotal = cats.reduce((s, c) => s + (c.tokens || 0), 0) || used || 1

  const hasCacheReport = Number.isFinite(cachePct) && cachePct > 0
  const cacheLabel = hasCacheReport ? `${Math.round(cachePct)}%` : '—'

  const panel = jsxs('div', {
    className: 'flex w-full flex-col gap-2',
    children: [
      jsx('div', {
        className: 'text-[0.6875rem] font-medium text-foreground',
        children: 'Context'
      }),
      jsxs('div', {
        className: 'flex items-baseline justify-between gap-2 tabular-nums',
        children: [
          jsx('span', {
            className: 'text-[0.6875rem] text-(--ui-text-tertiary)',
            children: hasWindow ? `${estimated ? '~' : ''}${fmtTok(used)}` : '—'
          }),
          jsx('span', {
            className: 'text-[0.6875rem] text-(--ui-text-tertiary)',
            children: hasWindow ? fmtTok(contextMax) : ''
          })
        ]
      }),
      // Segmented by category when the breakdown is available (same look as
      // the built-in panel); flat fill as the graceful fallback.
      ...(hasCats
        ? [
            jsxs('div', {
              className: 'flex h-2 w-full overflow-hidden rounded-full bg-(--ui-stroke-tertiary)',
              children: cats.map((cat) =>
                jsx('span', {
                  className: 'h-full min-w-px',
                  style: {
                    background: cat.color,
                    width: `${(cat.tokens / catTotal) * 100}%`
                  }
                })
              )
            })
          ]
        : [
            jsxs('div', {
              className: 'flex h-2 w-full overflow-hidden rounded-full bg-(--ui-stroke-tertiary)',
              children: hasWindow
                ? jsx('span', { className: `h-full ${tone.bar}`, style: { width: `${pct}%` } })
                : null
            })
          ]),
      ...(hasCats
        ? [
            jsxs('ul', {
              className: 'flex flex-col gap-1',
              children: cats.map((cat) =>
                jsxs('li', {
                  className: 'flex items-center justify-between gap-2',
                  children: [
                    jsxs('span', {
                      className: 'flex min-w-0 items-center gap-2',
                      children: [
                        jsx('span', {
                          className: 'size-2 shrink-0 rounded-[2px]',
                          style: { background: cat.color }
                        }),
                        jsx('span', {
                          className: 'truncate text-[0.6875rem] text-muted-foreground',
                          children: cat.label || cat.id
                        })
                      ]
                    }),
                    jsx('span', {
                      className: 'shrink-0 tabular-nums text-[0.6875rem] text-muted-foreground',
                      children: `~${fmtTok(cat.tokens)}`
                    })
                  ]
                })
              )
            })
          ]
        : []),
      jsx('div', {
        className: `text-[0.6875rem] ${tone.text}`,
        children: `${pctText} of the context window`
      }),
      // Session spend: the number the sidebar sorts sessions by, so the meter
      // and the sidebar can never disagree about what this chat cost.
      ...(costFine
        ? [
            jsxs('div', {
              className: 'flex items-baseline justify-between gap-2 tabular-nums',
              children: [
                jsx('span', {
                  className: 'text-[0.6875rem] text-(--ui-text-tertiary)',
                  children: 'Session cost'
                }),
                jsx('span', {
                  className: 'text-[0.6875rem] text-(--ui-text-tertiary)',
                  children: `${costFine}${costSuffix}`
                })
              ]
            })
          ]
        : []),
      // Prompt cache: hit rate + live/cold traffic light, same colors as the chip.
      jsx('div', { className: 'h-px w-full bg-(--ui-stroke-tertiary)' }),
      jsxs('div', {
        className: 'flex items-baseline justify-between gap-2 tabular-nums',
        children: [
          jsx('span', {
            className: 'text-[0.6875rem] text-(--ui-text-tertiary)',
            children: 'Prompt cache'
          }),
          jsx('span', {
            className: `text-[0.6875rem] ${cacheTone || 'text-(--ui-text-tertiary)'}`,
            children: `${cacheLabel}${cacheState ? ` · ${cacheState}` : ''}`
          })
        ]
      })
    ]
  })

  return jsxs(Popover, {
    open,
    onOpenChange: setOpen,
    children: [
      // Tip must sit INSIDE the Popover root with PopoverTrigger as its
      // direct child (both asChild slots chain onto the button) — wrapping
      // the Tip around the Popover root breaks the tooltip trigger (the
      // root has no DOM node), which is why the context hover vanished.
      jsx(Tip, {
        label: open ? null : tipText,
        children: jsx(PopoverTrigger, {
          asChild: true,
          children: jsx(Button, {
            variant: 'ghost',
            size: 'xs',
            className: 'gap-1 rounded-[4px]',
            'aria-label': 'Context and prompt cache',
            children: [
              jsx(icons.Box, { className: 'size-3' }),
              jsx('span', { className: `text-[0.6875rem] ${tone.text}`, children: pctText }),
              jsx(cacheLive === true ? icons.Flame : cacheLive === false ? icons.Snowflake : icons.Layers3, {
                className: `size-3 ${cacheTone}`
              }),
              jsx('span', {
                className: `text-[0.6875rem] ${cacheTone || 'text-(--ui-text-tertiary)'}`,
                children: cacheLabel
              }),
              ...(costChip
                ? [
                    jsx(icons.CreditCard, { className: 'size-3 text-(--ui-text-tertiary)' }),
                    jsx('span', {
                      className: 'text-[0.6875rem] text-(--ui-text-tertiary)',
                      children: costChip
                    })
                  ]
                : [])
            ]
          })
        })
      }),
      jsx(PopoverContent, {
        side: 'top',
        align: 'end',
        // Close ONLY on an outside click (plus Escape / chip toggle).
        onOpenAutoFocus: (e) => e.preventDefault(),
        onFocusOutside: (e) => e.preventDefault(),
        'aria-label': 'Context usage',
        children: panel
      })
    ]
  })
}

export default {
  id: ID,
  name: 'Context Meter',
  register(ctx) {
    ctx.register({
      id: 'chip-context',
      area: 'statusBar.right',
      order: 145,
      render: () => jsx(ContextChip, { ctx })
    })
  }
}