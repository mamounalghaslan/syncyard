// The filters of the Models page: rows of choices, which of them are pressed, and what fits them.
import { $, data, el } from "./app.js"

export const TYPES = { llm: "LLM", vlm: "VLM", asr: "ASR", clip: "CLIP", ocr: "OCR", tts: "TTS", embedding: "Embedding", image: "Image generation" }
const GB = 1e9

export const runtimesOf = m => [...new Set([...m.runtimes, ...m.versions.map(v => v.runtime)])]
// A model for speech has a file that hears, not one that sees
export const canImages = m => m.type !== "asr" && Boolean(m.companions.mmproj || m.versions.some(v => v.told.images))

const sizes = { small: s => s > 0 && s <= 8 * GB, medium: s => s > 8 * GB && s <= 24 * GB, large: s => s > 24 * GB } // a size that isn't known is in none
// A file without a template is written down as one that thinks, whatever it is for
export const canThinking = m => m.thinking && ["llm", "vlm", "ocr"].includes(m.type)
const can = { images: canImages, thinking: canThinking, tools: m => m.tools }
const status = { loadable: m => !m.missing, none: () => false, new: m => m.new, away: m => m.away }
const same = names => names.map(name => [name, name])

// A row has its choices as [key, label], and says whether a model's file has one. `other` says it for what no runtime
// opens: a row without it is one only a model can answer. In a row with `all`, everything pressed must fit.
const read = () => [
  { key: "type", label: "Type", choices: Object.entries(TYPES), model: (m, c) => m.type === c, other: (o, c) => o.type === c },
  { key: "runtime", label: "Runtime", choices: same(Object.keys(data.runtimes)), model: (m, c) => runtimesOf(m).includes(c) },
  { key: "can", label: "Can do", all: true, choices: [["images", "Images"], ["thinking", "Thinking"], ["tools", "Tools"]], model: (m, c) => can[c](m) },
  { key: "size", label: "Size", choices: [["small", "Up to 8 GB"], ["medium", "8–24 GB"], ["large", "Over 24 GB"]],
    model: (m, c) => sizes[c](m.size), other: (o, c) => sizes[c](o.size) },
  { key: "context", label: "Context", choices: [["32", "32K+"], ["128", "128K+"], ["256", "256K+"]], model: (m, c) => m.context >= c * 1000 },
  { key: "status", label: "Status", choices: [["loadable", "Loadable"], ["none", "No runtime"], ["new", "New"], ["away", "Not connected"]],
    model: (m, c) => status[c](m), other: (o, c) => c === "none" },
  { key: "folder", label: "Folder", choices: same(data.modelDirectories.map(d => d.path)), model: (m, c) => m.folder === c, other: (o, c) => o.root === c },
  { key: "pi", label: "In Pi", choices: [["yes", "In Pi"], ["no", "Not in Pi"]], model: (m, c) => m.harness.in === (c === "yes") },
]

let rows = [] // as of the last look at the setup
let open = false // whether the rows are shown
const pressed = {} // the keys of the pressed choices, by row
const of = key => pressed[key] ??= new Set()

// Read the rows again. A pressed runtime or folder that is no longer in the setup is let go.
export function prepare() {
  rows = read()
  for (const row of rows) for (const c of of(row.key)) if (!row.choices.some(([key]) => key === c)) of(row.key).delete(c)
}

function fitsRow(row, set, item, isModel) {
  const has = isModel ? row.model : row.other
  if (!set.size) return true
  return Boolean(has) && [...set][row.all ? "every" : "some"](c => has(item, c))
}

// `instead` puts other choices in the place of one row's pressed ones, to see what they would show
const fitsRows = (item, isModel, instead) => rows.every(row => fitsRow(row, instead?.key === row.key ? instead.set : of(row.key), item, isModel))

export const fits = m => fitsRows(m, true)
export const fitsOther = o => fitsRows(o, false)
export const pressedCount = () => rows.reduce((n, row) => n + of(row.key).size, 0)
// The one runtime that is pressed, for opening a card under it
export const oneRuntime = () => of("runtime").size === 1 ? [...of("runtime")][0] : ""

// Draws the button, the pressed choices and the rows. `cards` and `others` are what the search and the favorites leave.
export function drawFilters(cards, others, redraw) {
  const n = pressedCount(), opener = $("filtersButton")
  const again = () => { redraw(); if (!document.activeElement?.dataset.key) opener.focus() } // what had the keyboard may be gone
  const toggle = (row, c) => () => { of(row.key).has(c) ? of(row.key).delete(c) : of(row.key).add(c); again() }
  const shows = (row, c) => {
    const instead = { key: row.key, set: new Set(row.all ? [...of(row.key), c] : [c]) }
    return cards.filter(card => card.files.some(m => fitsRows(m, true, instead))).length + others.filter(o => fitsRows(o, false, instead)).length
  }
  opener.textContent = n ? `Filters · ${n}` : "Filters"
  opener.setAttribute("aria-expanded", open)
  opener.onclick = () => { open = !open; redraw() }

  $("active").hidden = !n
  $("active").replaceChildren(...rows.flatMap(row => row.choices.filter(([c]) => of(row.key).has(c)).map(([c, label]) => {
    const chip = el("button", label + " ✕", "chip")
    chip.setAttribute("aria-label", "Remove filter " + label)
    chip.dataset.key = `chip ${row.key} ${c}`
    chip.onclick = toggle(row, c)
    return chip
  })))
  const clear = el("button", "Clear all")
  clear.id = "clear"
  clear.dataset.key = "clear"
  clear.onclick = () => { for (const row of rows) of(row.key).clear(); again() }
  $("active").append(clear)

  $("filters").hidden = !open
  $("filters").replaceChildren(...rows.map(row => {
    const line = el("div", undefined, "frow"), seg = el("div", undefined, "seg")
    seg.id = "flt-" + row.key
    seg.setAttribute("role", "group")
    seg.setAttribute("aria-label", row.label)
    seg.append(...row.choices.map(([c, label]) => {
      const b = el("button"), on = of(row.key).has(c), count = shows(row, c)
      b.append(el("span", label, "l"), " ", el("span", count.toLocaleString("en"), "n"))
      b.dataset.choice = c
      b.dataset.key = `filter ${row.key} ${c}`
      b.setAttribute("aria-pressed", on)
      b.disabled = !count && !on // a pressed one can always be let go
      b.onclick = toggle(row, c)
      return b
    }))
    line.append(el("span", row.label, "dim"), seg)
    return line
  }))
}
