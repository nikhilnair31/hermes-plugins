/**
 * Voice Enrichment - STT/TTS voice controls in the desktop app statusbar.
 * Chip: mic button that opens an attached popover (upward, right-aligned -
 * the tv-remote/radio pattern), not a modal. Two sections:
 *   - Voice tags (Delivery / Mood / Sounds) via the plugin backend.
 *   - Router engine routing (STT + TTS: auto / doom / nitro), fetched direct
 *     from the voice-router on nitro (CORS-open endpoints). No backend restart
 *     needed for routing changes.
 *   - A live engine line per host under each direction: is the engine up, and
 *     which model it serves. The plugin backend pings all four (nitro is
 *     localhost there, Doom is on the tailnet) and returns model ids.
 *
 * The engine NAMES move when the voice stack moves, so nothing here is
 * hardcoded: model ids come from each service's own /health, the redux unit's
 * environment, and the Leokani model dir config.
 * Reload via Ctrl+K -> "Reload desktop plugins".
 */
import {
  Button,
  Popover,
  PopoverContent,
  PopoverTrigger,
  Switch,
  Tip,
  haptic,
  host,
  icons
} from '@hermes/plugin-sdk'
import { jsx, jsxs } from 'react/jsx-runtime'
import { useEffect, useState } from 'react'

const ID = 'voice-enrichment'
const ROUTER = 'http://100.124.34.102:5100'
const MODES = ['auto', 'doom', 'nitro']

const TIP_MASTER =
  'Delivery: adds the bracketed [prosody ...] line to YOUR voice turns - volume, rate, pauses, pitch range, emphasis. The tagger (prosody-rs) runs on Doom at :42981. Off = plain transcript, no tagger call. HA and the ring are unaffected either way.'
const TIP_EMOTION =
  'Mood: adds tone= when the emotion score passes 0.7. emotion2vec runs beside the tagger on Doom (:42981). Off = no tone tag and no emotion call.'
const TIP_EVENTS =
  'Sounds: adds events= for laughs, coughs, sighs, crying, shouting and breath. YAMNet runs inside the tagger on Doom. Off = no event tags.'
const TIP_STT =
  'Speech-to-text. auto = Parakeet Unified 0.6B on Doom (:5094) first, inside a 0.75 s budget; Parakeet Redux on nitro (:5106) takes the rest. doom = force Doom only. nitro = force Redux on nitro, Doom skipped.'
const TIP_TTS =
  'Text-to-speech. auto = the Doom engine on :3001 first; Leokani-tts 4.5M on nitro (:10201, Wyoming) when Doom fails or its breaker opens. doom = force Doom. nitro = force Leokani.'
const MODE_TIPS = {
  auto: 'Auto: the Doom engine first, the nitro engine catches failures. The normal setting.',
  doom: 'Force Doom: Parakeet Unified 0.6B for speech-to-text, the Doom audio.cpp engine for text-to-speech.',
  nitro: 'Force nitro: Parakeet Redux for speech-to-text, Leokani-tts for text-to-speech. Use when Doom is asleep.'
}
const TIP_ENGINES =
  'Routing per direction. auto needs no change. A change here applies to every consumer of the router: desktop voice, Home Assistant, and the ring.'

async function getRouting() {
  const r = await fetch(`${ROUTER}/debug/routing`, { signal: AbortSignal.timeout(4000) })
  if (!r.ok) throw new Error(`routing ${r.status}`)
  return r.json()
}

async function postRouting(part) {
  const r = await fetch(`${ROUTER}/debug/routing`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(part),
    signal: AbortSignal.timeout(4000)
  })
  if (!r.ok) throw new Error(`routing ${r.status}`)
  return r.json()
}

async function getEngines(ctx) {
  const r = await ctx.rest('/engines')
  if (!r || !Array.isArray(r.engines)) throw new Error('no engine data')
  return r
}

// Section heading in the app's own uppercase micro-label style.
function Section({ label, note, tip, children }) {
  const heading = jsx('span', {
    className: 'cursor-default text-[0.6875rem] uppercase tracking-wide text-(--ui-text-quaternary)',
    children: label
  })
  return jsxs('div', {
    className: 'flex flex-col gap-1.5',
    children: [
      jsxs('div', {
        className: 'flex items-baseline justify-between gap-2',
        children: [
          tip ? jsx(Tip, { label: tip, children: heading }) : heading,
          note
            ? jsx('span', {
                className: 'text-[0.6875rem] text-(--ui-text-quaternary)',
                children: note
              })
            : null
        ]
      }),
      children
    ]
  })
}

function EnrichmentChip({ ctx }) {
  const [open, setOpen] = useState(false)
  const [st, setSt] = useState(null)
  const [stErr, setStErr] = useState(false)
  const [pend, setPend] = useState(null)
  const [rt, setRt] = useState(null)
  const [rtPend, setRtPend] = useState(null)
  const [rtErr, setRtErr] = useState(null)
  const [eng, setEng] = useState(null)
  const [engErr, setEngErr] = useState(null)

  useEffect(() => {
    if (!open) return
    let dead = false
    const tick = async () => {
      try {
        const r = await getEngines(ctx)
        if (!dead) {
          setEng(r)
          setEngErr(null)
        }
      } catch (e) {
        if (!dead) setEngErr(String(e && e.message ? e.message : e))
      }
    }
    tick()
    const t = setInterval(tick, 15000)
    return () => {
      dead = true
      clearInterval(t)
    }
  }, [open, ctx])

  useEffect(() => {
    if (!open) return
    let dead = false
    const tick = async () => {
      const s = await ctx.rest('/state').catch(() => null)
      if (dead) return
      if (s) {
        setSt(s)
        setStErr(false)
      } else {
        setStErr(true)
      }
    }
    tick()
    const t = setInterval(tick, 5000)
    return () => {
      dead = true
      clearInterval(t)
    }
  }, [open, ctx])

  useEffect(() => {
    if (!open) return
    let dead = false
    const tick = async () => {
      try {
        const r = await getRouting()
        if (!dead) {
          setRt(r)
          setRtErr(null)
        }
      } catch (e) {
        if (!dead) setRtErr(String(e && e.message ? e.message : e))
      }
    }
    tick()
    const t = setInterval(tick, 5000)
    return () => {
      dead = true
      clearInterval(t)
    }
  }, [open])

  const flip = async (target, enabled) => {
    haptic('tap')
    setPend(target)
    try {
      const s = await ctx.rest('/toggle', { method: 'POST', body: { target, enabled } })
      if (s && s.ok) setSt(s)
      else host.notify({ kind: 'error', message: (s && s.error) || 'Toggle failed' })
    } catch {
      host.notify({ kind: 'error', message: 'Voice enrichment backend unreachable' })
    } finally {
      setPend(null)
    }
  }

  const pick = async (key, mode) => {
    haptic('tap')
    setRtPend(key)
    try {
      const r = await postRouting({ [key]: mode })
      if (r && r.routing) {
        setRt(r)
        setRtErr(null)
      } else {
        host.notify({ kind: 'error', message: (r && r.error) || 'Routing change failed' })
      }
    } catch {
      host.notify({ kind: 'error', message: 'Voice router unreachable' })
    } finally {
      setRtPend(null)
    }
  }

  const masterOn = !!(st && st.enrichment)
  const alive = !!(st && st.ok)
  const routing = rt && rt.routing ? rt.routing : null

  // Name the upstream that actually failed. The backend reports one error per
  // dependency, so a dead tagger must not be reported as a dead router.
  const failKeys = st && st.errors ? Object.keys(st.errors) : []
  const failLine = failKeys.includes('router')
    ? 'voice-router on nitro is unreachable'
    : failKeys.includes('tagger')
      ? 'prosody tagger on Doom is unreachable'
      : 'voice backend is unreachable'
  const notice = !st
    ? stErr
      ? 'plugin backend unreachable - reload desktop plugins'
      : null
    : !alive
      ? failLine
      : rtErr
        ? 'router unreachable - engines locked'
        : null

  const switchRow = (target, label, tip, on, dim, first) =>
    jsxs('div', {
      className: `flex items-center justify-between gap-3 py-1.5${
        first ? '' : ' border-t border-(--ui-stroke-secondary)'
      }`,
      style: dim ? { opacity: 0.5 } : undefined,
      children: [
        jsx(Tip, {
          label: tip,
          children: jsx('span', {
            className: 'cursor-default text-sm text-(--ui-text-secondary)',
            children: label
          })
        }),
        jsx(Switch, {
          checked: !!on,
          disabled: pend === target || !alive,
          onCheckedChange: (v) => flip(target, v)
        })
      ]
    })

  // Live engine line per host: which one answers right now, and its model id.
  const engineStatus = (kind) => {
    const rows = eng && eng.engines ? eng.engines.filter((e) => e.kind === kind) : []
    if (!rows.length) {
      return jsx('div', {
        className: 'px-0.5 text-[0.6875rem] text-(--ui-text-quaternary)',
        children: engErr ? 'engine check unavailable' : 'checking engines…'
      })
    }
    return jsx('div', {
      className: 'flex w-full flex-col gap-0.5',
      children: rows.map((e) => {
        // One short line only: what the row cannot show itself.
        const why = String(e.error || '').toLowerCase()
        const tip = e.up
          ? [e.ms != null ? `${e.ms} ms` : null, e.engine].filter(Boolean).join(' · ')
          : why.includes('timed out')
            ? 'timed out'
            : why.includes('refused')
              ? 'refused'
              : 'no answer'
        const tint = e.up ? 'text-(--ui-text-secondary)' : 'text-destructive'
        // Plain `title` on the row: a Tip wrapper is itself the flex item, so
        // the row cannot shrink inside the popover and the text bleeds out.
        return jsxs('div', {
          key: `${kind}-${e.host}`,
          title: tip,
          className: 'flex w-full min-w-0 items-baseline gap-1.5',
          children: [
            jsx('span', {
              className: `w-9 shrink-0 text-[0.6875rem] ${
                e.up ? 'text-(--ui-text-quaternary)' : 'text-destructive'
              }`,
              children: e.host
            }),
            jsx('span', {
              className: `min-w-0 flex-1 truncate whitespace-nowrap text-[0.6875rem] ${tint}`,
              children: e.model || (e.up ? 'up' : 'no answer')
            }),
            jsx('span', {
              className: `size-1.5 shrink-0 rounded-full ${
                e.up ? 'bg-emerald-500' : 'bg-red-500'
              }`,
              'aria-label': e.up ? `${e.host} ${kind} up` : `${e.host} ${kind} down`
            })
          ]
        })
      })
    })
  }

  const engineRow = (key, label, tip) => {
    const val = routing ? routing[key] : null
    return jsxs('div', {
      className: 'flex flex-col gap-1.5',
      children: [
        jsx(Tip, {
          label: tip,
          children: jsx('span', {
            className: 'cursor-default text-sm text-(--ui-text-secondary)',
            children: label
          })
        }),
        jsx('div', {
          className: 'grid grid-cols-3 gap-1 rounded-md border border-(--ui-stroke-secondary) p-1',
          children: MODES.map((m) =>
            jsx(
              Tip,
              {
                label: MODE_TIPS[m],
                children: jsx(Button, {
                  variant: val === m ? 'secondary' : 'ghost',
                  size: 'xs',
                  className: 'w-full',
                  disabled: rtPend === key || rtErr !== null,
                  onClick: () => pick(key, m),
                  children: m
                })
              },
              m
            )
          )
        }),
        engineStatus(key)
      ]
    })
  }

  const routeNote = routing ? `stt ${routing.stt} · tts ${routing.tts}` : null

  const panel = jsxs('div', {
    className: 'flex w-64 flex-col gap-3',
    children: [
      notice
        ? jsx('div', {
            className:
              'rounded-md border border-(--ui-stroke-secondary) px-2 py-1 text-xs text-destructive',
            children: notice
          })
        : null,
      jsx(Section, {
        label: 'Voice tags',
        children: jsx('div', {
          className: 'rounded-md border border-(--ui-stroke-secondary) px-2',
          children: [
            switchRow('enrichment', 'Delivery', TIP_MASTER, masterOn, false, true),
            switchRow('emotion', 'Mood', TIP_EMOTION, st && st.emotion, !masterOn, false),
            switchRow('events', 'Sounds', TIP_EVENTS, st && st.events, !masterOn, false)
          ]
        })
      }),
      jsx(Section, {
        label: 'Engines',
        note: routeNote,
        tip: TIP_ENGINES,
        children: jsxs('div', {
          className: 'flex flex-col gap-2',
          children: [
            engineRow('stt', 'Speech-to-text', TIP_STT),
            engineRow('tts', 'Text-to-speech', TIP_TTS)
          ]
        })
      })
    ]
  })

  const downEngines = eng && eng.engines ? eng.engines.filter((e) => !e.up) : []
  const engNote = downEngines.length
    ? ` · down: ${downEngines.map((e) => `${e.host} ${e.kind}`).join(', ')}`
    : ''

  const chipTip = open
    ? null
    : !st
      ? 'Voice tags'
      : routing
        ? `Voice: tags ${masterOn ? 'on' : 'off'} · stt ${routing.stt} · tts ${routing.tts}${engNote}`
        : `Voice: tags ${masterOn ? 'on' : 'off'}${engNote}`

  return jsx('span', {
    className: 'inline-flex h-full items-center',
    children: jsxs(Popover, {
      open,
      onOpenChange: setOpen,
      children: [
        jsx(Tip, {
          label: chipTip,
          children: jsx(PopoverTrigger, {
            asChild: true,
            children: jsx(Button, {
              variant: 'ghost',
              size: 'icon-xs',
              'aria-label': 'Voice tags and engine routing',
              children: jsx(icons.Mic, {
                className: 'size-3',
                style: st && !masterOn ? { opacity: 0.45 } : undefined
              })
            })
          })
        }),
        jsx(PopoverContent, {
          side: 'top',
          align: 'end',
          // Close on an outside click (plus the chip toggle / Escape), same
          // rule as the tv-remote panel: block the focus-outside path the app
          // fires on plain mouse movement, keep real outside clicks working.
          onOpenAutoFocus: (e) => e.preventDefault(),
          onFocusOutside: (e) => e.preventDefault(),
          'aria-label': 'Voice tags and engine routing',
          children: panel
        })
      ]
    })
  })
}

export default {
  id: ID,
  name: 'Voice Tags',
  register(ctx) {
    ctx.register({
      id: 'chip',
      area: 'statusBar.right',
      order: 151,
      render: () => jsx(EnrichmentChip, { ctx })
    })
  }
}
