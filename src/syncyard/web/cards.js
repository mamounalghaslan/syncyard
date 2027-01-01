// The shelf of the Models page: every model as a card, and below them what no runtime opens.
import { $, act, api, data, el, keepFocus, openFolders, runtimeClass, several, size, state } from "./app.js"
import { TYPES, canImages, canThinking, drawFilters, fits, fitsOther, oneRuntime, prepare, pressedCount, runtimesOf } from "./filters.js"

const KEPT = "syncyard.cards" // where the browser keeps the order
let favorites = false // only what has a star
let opened = "", open = () => {} // the open model's name, and what opens one: (name, runtime, version)

export { runtimesOf }
export const isOn = m => m.name === state.model && ["loading", "running"].includes(state.state)
// A server on older settings: Pi must not be told the saved ones before a restart
export const waits = name => state.older && isOn({ name })

// A card is one title, which can have several files
const cards = () => [...Map.groupBy(data.models, m => m.title)].map(([title, files]) => ({ title, files }))
export const cardOf = name => cards().find(c => c.files.some(m => m.name === name))

// ---- The order

const names = new Intl.Collator("en", { numeric: true, sensitivity: "base" })
const ways = { name: "Name", size: "Size", rating: "Rating" }
const values = {
  name: () => 0,
  size: card => Math.max(...card.files.map(m => m.size)),
  rating: card => card.files.reduce((most, m) => m.rating && !(most > m.rating.likes) ? m.rating.likes : most, null),
}
const familyOf = card => card.files.find(m => m.family)?.family ?? ""
const starred = card => card.files.some(m => m.favorite)
const hasStarredVersion = card => card.files.some(m => m.versions.some(v => v.favorite))

let order = { by: "name", down: false, families: false }
try {
  const { by, down, families } = JSON.parse(localStorage.getItem(KEPT)) ?? {}
  if (Object.hasOwn(ways, by)) order = { by, down: down === true, families: families === true }
} catch {} // nothing kept, or nothing that makes sense

// "down" begins with the largest, or with Z. What is equal goes by name, and what has no rating is last both ways.
export function arrange(cards, by, down) {
  const way = down ? -1 : 1, value = values[by], byName = (a, b) => names.compare(a.title, b.title)
  return cards.toSorted((a, b) => {
    const x = value(a), y = value(b)
    if (by === "name") return way * byName(a, b)
    return (x === null) - (y === null) || way * (x - y) || byName(a, b)
  })
}

function reorder(change) {
  Object.assign(order, change)
  try { localStorage.setItem(KEPT, JSON.stringify(order)) } catch {} // then it lasts until the page is closed
  keepFocus(drawShelf)
}

// ---- Drawing

// A button that is pressed or not, and gets the keyboard back after a redraw
export function pressed(b, key, on, go) {
  b.dataset.key = key
  b.setAttribute("aria-pressed", on)
  b.onclick = go
  return b
}

export function star(b, on, go) {
  b.textContent = on ? "★" : "☆"
  b.title = on ? "Remove from favorites" : "Add to favorites"
  return pressed(b, b.getAttribute("aria-label"), on, go)
}

export const hearts = likes => "♥ " + likes.toLocaleString("en")

export const gone = m => m.away ? "not connected" : m.missing ? "file missing" : ""

function tag({ files }) {
  if (files.some(isOn)) return [state.state, state.state]
  if (files.every(m => m.missing)) return [files.every(m => m.away) ? "not connected" : "file missing", "gone"]
  return files.some(m => m.new) ? ["new", "new"] : null
}

// The types of a card's files, which are nearly always one
const types = ({ files }) => Object.keys(TYPES).filter(t => files.some(m => m.type === t)).map(t => TYPES[t]).join(" / ")

const marks = ({ files }) => [types({ files }),
  files.some(canImages) && "images",
  files.some(canThinking) && "thinking",
  files.some(m => m.harness.in) && "in Pi"].filter(Boolean).join(" · ")

// One runtime of a card, its favorite versions, and where the model goes with it: on the disk, and when it last ran, in the PC's memory and on the graphics card
function drawPart(m, runtime, named) {
  const box = el("div", undefined, "part"), head = el("div", undefined, "top"), list = el("dl")
  const held = m.memory?.runtime === runtime ? m.memory : {}
  head.append(el("span", runtime || "no runtime", "runtime " + (runtime ? runtimeClass(runtime) : "dim")))
  if (named) head.append(el("span", m.name, "file dim"))
  const stars = el("div", undefined, "stars")
  for (const v of m.versions.filter(v => v.favorite && v.runtime === runtime)) { // another part can have a version with the same name
    const b = el("button", undefined, "favv")
    b.append(el("i", "★ "), v.name)
    b.title = "Open with this version"
    b.dataset.key = `favorite ${m.name} ${v.name}`
    b.onclick = () => open(m.name, runtime, v.name)
    stars.append(b)
  }
  if (stars.firstChild) head.append(stars)
  for (const [name, bytes] of [["Disk", m.size], ["RAM", held.ram], ["VRAM", held.vram]]) {
    const pair = el("div")
    pair.append(el("dt", name), el("dd", bytes === undefined || bytes === null ? "–" : size(bytes)))
    list.append(pair)
  }
  box.append(head, list)
  return box
}

const measured = ({ version, runtime, measured }) => `RAM and VRAM: measured with ${version} on ${runtime}, `
  + new Date(measured * 1000).toLocaleString("en-GB", { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" })
  + ". They include the context and the server's own memory."

function drawCard(card) {
  const box = el("article", undefined, "card"), title = el("button", card.title, "open"), head = el("div", undefined, "top")
  const mark = tag(card), parts = card.files.flatMap(m => (runtimesOf(m).length ? runtimesOf(m) : [""]).map(rt => [m, rt]))
  box.dataset.title = card.title
  box.classList.toggle("sel", card.files.some(m => m.name === opened))
  box.classList.toggle("on", card.files.some(isOn))
  box.classList.toggle("away", card.files.every(m => m.away))
  title.dataset.key = "model " + card.title
  title.setAttribute("aria-expanded", card.files.some(m => m.name === opened))
  title.onclick = () => {
    const m = card.files.find(isOn) ?? card.files.find(x => !x.missing && fits(x)) ?? card.files.find(x => !x.missing) ?? card.files[0]
    open(m.name, runtimesOf(m).includes(oneRuntime()) ? oneRuntime() : undefined)
  }
  title.title = card.files.filter(m => m.memory).map(m => measured(m.memory)).join("\n") // the title covers the whole card
  head.append(title)
  if (starred(card)) {
    const fav = el("span", "★", "fav")
    fav.setAttribute("role", "img")
    fav.setAttribute("aria-label", "Favorite")
    head.append(fav)
  }
  if (mark) head.append(el("span", mark[0], "tag " + mark[1]))
  box.append(head, ...parts.map(([m, rt]) => drawPart(m, rt, parts.filter(([, other]) => other === rt).length > 1)))
  const low = el("div", undefined, "marks top"), rating = values.rating(card)
  low.append(el("span", marks(card)))
  if (rating !== null) {
    const heart = el("span", hearts(rating), "heart")
    heart.title = "Likes on Hugging Face"
    low.append(heart)
  }
  box.append(low)
  return box
}

function drawOther(other) {
  const box = el("article", undefined, "card other"), row = el("div", undefined, "top")
  box.title = other.folder
  row.append(el("span", other.title), el("span", size(other.size), "tag"))
  box.append(row)
  if (other.type) box.append(el("div", TYPES[other.type], "marks"))
  return box
}

function grid(boxes) {
  const g = el("div", undefined, "grid")
  g.append(...boxes)
  return g
}

function heading(text, n) {
  const h = el("h3", text, "section")
  h.append(" ", el("span", n, "dim"))
  return h
}

// The cards in one piece, or a piece for each family, with the ones without a family last
function sections(cards) {
  if (!order.families) return cards.length ? [grid(cards.map(drawCard))] : []
  return [...Map.groupBy(cards, familyOf)].sort(([a], [b]) => !a - !b || names.compare(a, b))
    .flatMap(([family, some]) => [heading(family || "No family", some.length), grid(some.map(drawCard))])
}

export function drawCards(name, go) {
  opened = name
  open = go
  drawShelf()
}

function drawShelf() {
  prepare()
  $("favorites").setAttribute("aria-pressed", favorites)
  $("family").checked = order.families
  $("sort").replaceChildren(...Object.entries(ways).map(([by, label]) => {
    const now = by === order.by, b = pressed(el("button", label), "sort " + by, now, () => reorder({ by, down: now ? !order.down : by !== "name" }))
    if (!now) return b
    const arrow = el("span", order.down ? " ↓" : " ↑")
    arrow.setAttribute("aria-hidden", true)
    b.append(arrow)
    b.title = "Press again to reverse"
    return b
  }))
  const q = $("search").value.trim().toLowerCase(), all = cards()
  const liked = card => starred(card) || hasStarredVersion(card)
  // What the search and the favorites leave, before the filters: each of their choices says how many of these it would show
  const found = all.filter(({ title, files }) => (title + " " + files.map(m => m.name).join(" ")).toLowerCase().includes(q) && (!favorites || liked({ title, files })))
  const loose = favorites ? [] : data.others.filter(o => o.title.toLowerCase().includes(q))
  const others = loose.filter(fitsOther)
  $("cards").replaceChildren(...sections(arrange(found.filter(card => card.files.some(fits)), order.by, order.down)))
  // With a filter pressed, what no runtime opens may be all that fits: then nothing is missing
  if (!$("cards").children.length && !(pressedCount() && others.length)) $("cards").append(el("p", !all.length ? "No models yet." : favorites && !all.some(liked)
    ? "No favorites yet. Open a model and star it, or one of its versions, to keep it here." : "No model matches.", "dim"))
  if (!data.modelDirectories.length) {
    const b = el("button", "Add a model folder")
    b.onclick = openFolders
    $("cards").append(b)
  }
  $("others").hidden = !others.length
  $("others").replaceChildren(heading("No runtime opens these", others.length), grid(others.map(drawOther)))
  $("found").textContent = `${several(all.length, "model")} in ${several(data.modelDirectories.length, "folder")}`
  drawFilters(found, loose, () => keepFocus(drawShelf))
}

// How the check for ratings goes, or when the last one was. Drawn at every look, without the cards.
export function drawChecked() {
  const { checking, of, checked, error } = state.ratings, day = new Date(checked * 1000), today = new Date()
  const when = day.toDateString() === today.toDateString() ? "today"
    : day.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: day.getFullYear() === today.getFullYear() ? undefined : "numeric" })
  $("refresh").disabled = checking > 0
  $("checked").textContent = checking ? `Checking ${checking} of ${of}` : error ? error : !checked ? "Never checked"
    : `Checked ${when}, ${data.models.filter(m => m.rating).length} of ${data.models.length} found`
}

$("refresh").onclick = () => {
  $("refresh").disabled = true // the next look says when it can be pressed again
  act(() => api("ratings/refresh", {}))
}
$("found").onclick = openFolders
$("search").oninput = drawShelf
$("favorites").onclick = () => { favorites = !favorites; drawShelf() }
$("family").onchange = e => reorder({ families: e.target.checked })
