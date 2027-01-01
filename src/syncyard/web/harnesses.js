// The Harnesses page: which models Pi knows, and whether what it knows is still right.
import { $, act, api, ask, data, difference, el, register, runtimeClass, setPage, size } from "./app.js"
import { waits } from "./cards.js"
import { openModel } from "./models.js"

const pi = () => data.harnesses.pi
const behind = e => ["out of date", "not in Pi yet"].includes(e.state)
const put = model => act(() => api("harness/put", { model }))

async function remove({ name, provider, state, isDefault }) {
  const copy = state === "another copy"
  const text = (copy ? `Only this copy, in Pi's provider ${provider}, is removed.` : "Pi's own settings for this model, such as its temperatures, come back if you add it again. The model file and its versions stay.")
    + " Pi's file is backed up first." + (isDefault ? "\n\nThis is Pi's default model, so pick another default in Pi afterwards." : "")
  if (await ask(`Remove ${name} from Pi?`, text, [["ok", "Remove", "danger"], ["stay", "Cancel"]]) === "ok") act(() => api("harness/remove", { name, provider }))
}

function row(e) {
  const tr = el("tr"), state = el("td", e.state, e.state === "matches" ? "fine" : "stale"), buttons = el("td"), known = e.runtime in data.runtimes
  const late = behind(e) && waits(e.model), note = [...e.differences.map(difference), e.note, late && "Restart it, and Pi gets these by itself"].filter(Boolean).join(", ")
  if (note) state.append(el("small", note))
  if (e.isDefault) state.append(el("small", "Pi's default"))
  const shown = data.models.some(m => m.name === e.model) // not if it's hidden
  const first = { matches: shown && ["Open", () => { setPage("models"); openModel(e.model) }], "out of date": ["Update", () => put(e.model)],
    "not synced": ["Sync", () => put(e.model)], "not in Pi yet": ["Add", () => put(e.model)] }[e.state]
  for (const [label, go, cls] of [first, ["Remove", () => remove(e), "danger"]].filter(Boolean)) {
    const b = el("button", label, cls)
    b.dataset.key = `${label} ${e.name} ${e.provider}`
    b.disabled = go !== first?.[1] ? false : late
    b.onclick = go
    buttons.append(b, " ")
  }
  tr.append(el("td", e.name), el("td", e.runtime, known ? runtimeClass(e.runtime) : "dim"), el("td", e.context ? e.context.toLocaleString("en") : "–", "num"), state, buttons)
  return tr
}

function drawAdd() {
  const q = $("h-search").value.trim().toLowerCase()
  const free = data.models.filter(m => !m.harness.in && !m.harness.linked && !m.missing), some = free.filter(m => (m.title + " " + m.name).toLowerCase().includes(q))
  $("h-add").replaceChildren(...some.map(m => {
    const b = el("button")
    b.dataset.key = "add " + m.name
    b.setAttribute("aria-label", `Add ${m.name} to Pi`)
    b.append(el("span", m.title), el("span", "Add", "dim"), el("small", `${m.name} · ${size(m.size)}`, "dim"))
    b.disabled = waits(m.name)
    b.onclick = () => put(m.name)
    return b
  }))
  if (!some.length) $("h-add").append(el("span", free.length ? "No model matches." : "Pi has every model here.", "dim"))
}

function draw() {
  const { file, error, entries } = pi(), all = entries.filter(behind), old = all.filter(e => !waits(e.model)).length
  $("h-file").textContent = file
  $("h-error").textContent = error ?? ""
  $("h-error").hidden = !error
  $("h-table").hidden = $("h-side").hidden = !!error
  $("h-count").textContent = `Models in Pi (${entries.length})`
  $("h-all").textContent = old ? `Update all (${old})` : all.length ? "Waits for a restart" : "All up to date"
  $("h-all").disabled = !old
  $("h-models").replaceChildren(...entries.map(row))
  drawAdd()
}

$("h-all").onclick = () => act(() => api("harness/update-all", {}))
$("h-search").oninput = drawAdd

register("harnesses", { draw })
