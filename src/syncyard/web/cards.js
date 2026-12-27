// The shelf of the Models page: every model as a card, and below them what no runtime opens.
import { $, chooseDirectory, data, el, runtimeClass, size, state } from "./app.js"

let filter = "" // a runtime's name, or every one
let opened = "", open = () => {} // the open model's name, and what opens one: (name, runtime, version)

export const runtimesOf = m => [...new Set([...m.runtimes, ...m.versions.map(v => v.runtime)])]
export const isOn = m => m.name === state.model && ["loading", "running"].includes(state.state)

// A card is one title, which can have several files
const cards = () => [...Map.groupBy(data.models, m => m.title)].map(([title, files]) => ({ title, files }))
export const cardOf = name => cards().find(c => c.files.some(m => m.name === name))

// A button that is pressed or not, and gets the keyboard back after a redraw
export function pressed(b, key, on, go) {
  b.dataset.key = key
  b.setAttribute("aria-pressed", on)
  b.onclick = go
  return b
}

export const gone = m => m.away ? "not connected" : m.missing ? "file missing" : ""

function tag({ files }) {
  if (files.some(isOn)) return [state.state, state.state]
  if (files.every(m => m.missing)) return [files.every(m => m.away) ? "not connected" : "file missing", "gone"]
  return files.some(m => m.new) ? ["new", "new"] : null
}

const marks = ({ files }) => [
  files.some(m => m.companions.mmproj || m.versions.some(v => v.told.images)) && "images",
  files.some(m => m.thinking) && "thinking",
  files.some(m => m.harness.in) && "in Pi"].filter(Boolean).join(" · ")

function drawCard(card) {
  const box = el("article", undefined, "card"), title = el("button", card.title, "open"), head = el("div", undefined, "top")
  const row = el("div", undefined, "top"), sizes = el("div", undefined, "sizes"), mark = tag(card)
  box.dataset.title = card.title
  box.classList.toggle("sel", card.files.some(m => m.name === opened))
  box.classList.toggle("on", card.files.some(isOn))
  box.classList.toggle("away", card.files.every(m => m.away))
  title.dataset.key = "model " + card.title
  title.setAttribute("aria-expanded", card.files.some(m => m.name === opened))
  title.onclick = () => {
    const m = card.files.find(isOn) ?? card.files.find(x => !x.missing && runtimesOf(x).includes(filter)) ?? card.files.find(x => !x.missing) ?? card.files[0]
    open(m.name, runtimesOf(m).includes(filter) ? filter : undefined)
  }
  head.append(title)
  for (const m of card.files) {
    const file = el("span")
    for (const rt of runtimesOf(m)) file.append(el("span", rt, runtimeClass(rt)), " ")
    file.append(el("span", size(m.size), "dim"))
    sizes.append(file)
  }
  row.append(sizes)
  if (mark) row.append(el("span", mark[0], "tag " + mark[1]))
  box.append(head, row, el("div", marks(card), "marks"))
  return box
}

function drawOther(other) {
  const box = el("article", undefined, "card other"), row = el("div", undefined, "top")
  box.title = other.folder
  row.append(el("span", other.title), el("span", size(other.size), "tag"))
  box.append(row)
  return box
}

const several = (n, what) => `${n.toLocaleString("en")} ${what}${n === 1 ? "" : "s"}`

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

export function drawCards(name, go) {
  opened = name
  open = go
  drawShelf()
}

function drawShelf() {
  if (filter && !data.runtimes[filter]) filter = ""
  $("filter").replaceChildren(...["", ...Object.keys(data.runtimes)].map(rt =>
    pressed(el("button", rt || "All"), "filter " + rt, rt === filter, () => { filter = rt; drawShelf() })))
  const q = $("search").value.trim().toLowerCase(), all = cards()
  const some = all.filter(({ title, files }) => (title + " " + files.map(m => m.name).join(" ")).toLowerCase().includes(q)
    && (!filter || files.some(m => runtimesOf(m).includes(filter))))
  $("cards").replaceChildren(some.length ? grid(some.map(drawCard)) : el("p", all.length ? "No model matches." : "No models yet.", "dim"))
  if (!data.modelDirectories.length) {
    const b = el("button", "Choose a model directory")
    b.onclick = chooseDirectory
    $("cards").append(b)
  }
  const others = filter ? [] : data.others.filter(o => o.title.toLowerCase().includes(q))
  $("others").hidden = !others.length
  $("others").replaceChildren(heading("No runtime opens these", others.length), grid(others.map(drawOther)))
  $("found").textContent = `${several(all.length, "model")} in ${several(data.modelDirectories.length, "folder")}`
}

$("search").oninput = drawShelf
