// The Models page: the list, the settings of one model, its versions, and what a harness knows about it.
import { $, act, api, askText, chooseDirectory, data, difference, el, leave, quote, refresh, register, runtimeClass, size, state } from "./app.js"

const EXTRA = "extraArguments"
let filter = "" // a runtime's name, or every one
let name = "", runtime = "", version = "" // what is open; without a version, the newest
let form = {} // what is in the fields, as text
let base = {} // what it was before anyone typed
let errors = {}, command = []
let drawn = "" // what the fields were built from

const model = () => data.models.find(m => m.name === name)
const settings = () => data.runtimes[runtime].settings
const versions = () => model().versions.filter(v => v.runtime === runtime)
const open = () => versions().find(v => v.name === version) ?? versions().at(-1)

// ---- Values

// Everything a version says, as the fields show it
function values(v) {
  const given = v ? v.settings : Object.fromEntries(Object.entries(settings()).map(([k, s]) => [k, s.default]))
  const keys = [...new Set([...Object.keys(settings()), ...Object.keys(given)])]
  return { ...Object.fromEntries(keys.map(k => [k, String(given[k] ?? "")])), [EXTRA]: (v?.extraArguments ?? []).map(quote).join(" ") }
}

const label = k => k === EXTRA ? "Extra arguments" : settings()[k]?.label ?? k
const show = (k, v) => v === "" || v === undefined ? k === EXTRA ? "none" : "default"
  : settings()[k]?.type === "number" && Number.isFinite(Number(v)) ? Number(v).toLocaleString("en") : v
const compare = (from, to) => [...new Set([...Object.keys(from), ...Object.keys(to)])].filter(k => (from[k] ?? "") !== (to[k] ?? ""))
  .map(k => [k, `${label(k)}: ${show(k, from[k])} → ${show(k, to[k])}`])

// What the backend gets: numbers as numbers, anything else as typed, so that it can say what is wrong
function typed() {
  const given = Object.entries(form).filter(([k, v]) => k !== EXTRA && v.trim() !== "").map(([k, v]) =>
    [k, settings()[k]?.type === "number" && Number.isFinite(Number(v)) ? Number(v) : v])
  return { model: name, runtime, settings: Object.fromEntries(given), extra: form[EXTRA] }
}

// ---- Unsaved changes

const changes = () => name && model() ? compare(values(open()), form) : []
const dirty = () => changes().map(([, line]) => line)

function blocked() {
  const wrong = Object.keys(errors).filter(k => errors[k]), wanted = $("name").value.trim()
  if (wrong.length) return "Fix first: " + wrong.map(label).join(", ")
  return model().versions.some(v => v.name.toLowerCase() === wanted.toLowerCase()) ? `There is already a version called "${wanted}"` : ""
}

// While something is being saved or started, pressing again does nothing
let busy = false

async function once(action) {
  if (busy) return false
  busy = true
  mark()
  try { return await action() } finally { busy = false; mark() }
}

const saveNow = () => act(async () => {
  version = (await api("versions", { ...typed(), name: $("name").value })).name
  await refresh()
  undo()
})
const save = () => once(saveNow)

function undo() {
  base = values(open())
  form = { ...base }
  $("name").value = ""
  draw()
}

// ---- The command, and what is wrong with the settings: both come from the backend

let asked = 0, timer = 0

async function check() {
  const mine = ++asked
  try {
    const answer = await api("preview", typed())
    if (mine !== asked) return
    ;({ command, errors } = answer)
  } catch { return } // the next look at the state says what is wrong
  mark()
}

// ---- Drawing

export function openModel(n, rt, v) {
  const m = data.models.find(x => x.name === n)
  name = n
  version = v ?? (m.versions.find(x => x.name === m.current && (!rt || x.runtime === rt)) ?? m.versions.findLast(x => !rt || x.runtime === rt))?.name ?? ""
  runtime = rt ?? m.versions.find(x => x.name === version).runtime
  undo()
}

function draw() {
  drawList()
  if (!model()) {
    const first = data.models.find(isOn) ?? data.models.find(m => !m.missing) ?? data.models[0]
    $("model").hidden = $("side").hidden = !first
    if (first) openModel(first.name)
    return
  }
  if (!data.runtimes[runtime]) return openModel(name)
  if (versions().length && open().name !== version) version = open().name
  // What was typed stays; everything else follows the setup file
  const typing = compare(base, form).map(([k]) => [k, form[k]])
  base = values(open())
  form = { ...base, ...Object.fromEntries(typing) }
  $("title").textContent = model().title
  $("path").textContent = `${data.modelDirectory.replace(/\/$/, "")}/${model().file}`
  drawFiles(); drawFields(); drawVersions(); drawHarness(); mark(); check()
}

const groups = () => Map.groupBy(data.models, m => m.title)
const runtimesOf = m => [...new Set([...m.runtimes, ...m.versions.map(v => v.runtime)])]
const isOn = m => m.name === state.model && ["loading", "running"].includes(state.state)

function pressed(b, key, on, go) {
  b.dataset.key = key
  b.setAttribute("aria-pressed", on)
  b.onclick = go
  return b
}

function drawList() {
  if (filter && !data.runtimes[filter]) filter = ""
  $("filter").replaceChildren(...["", ...Object.keys(data.runtimes)].map(rt =>
    pressed(el("button", rt || "All"), "filter " + rt, rt === filter, () => { filter = rt; drawList() })))
  const q = $("search").value.trim().toLowerCase()
  const some = [...groups()].filter(([title, all]) => (title + " " + all.map(m => m.name).join(" ")).toLowerCase().includes(q)
    && (!filter || all.some(m => runtimesOf(m).includes(filter))))
  $("list").replaceChildren(...some.map(([title, all]) => {
    const b = el("button"), info = el("small"), mark = all.every(m => m.missing) ? ["file missing", "gone"] : all.some(m => m.new) ? ["new", "new"] : null
    b.dataset.key = "model " + title
    b.setAttribute("aria-current", all.some(m => m.name === name))
    b.append(el("span", (all.some(isOn) ? "● " : "") + title), el("small", size(Math.max(...all.map(m => m.size))), "dim"))
    ;[...new Set(all.flatMap(runtimesOf))].forEach((rt, i) => info.append(i ? "  " : "", el("span", rt, runtimeClass(rt))))
    b.append(info)
    if (mark) b.append(el("small", mark[0], "tag " + mark[1]))
    b.onclick = () => leave(() => {
      const m = all.find(x => runtimesOf(x).includes(filter)) ?? all.find(x => !x.missing) ?? all[0]
      openModel(m.name, filter || undefined)
    })
    return b
  }))
  if (!some.length) $("list").append(el("span", data.models.length ? "No model matches." : "No models yet.", "dim"))
  if (!data.modelDirectory) {
    const b = el("button", "Choose the model directory")
    b.onclick = chooseDirectory
    $("list").replaceChildren(b)
  }
  const more = [data.downloading && `${data.downloading} still downloading.`, data.unopened && `${data.unopened} other files there aren't models your runtimes can open.`]
  $("found").textContent = data.modelDirectory ? [`Models in ${data.modelDirectory}.`, ...more.filter(Boolean)].join(" ") : ""
}

function drawFiles() {
  const choices = groups().get(model().title).flatMap(m => runtimesOf(m).map(rt => [m, rt]))
  $("files").replaceChildren(...choices.map(([m, rt]) => {
    const b = pressed(el("button"), `file ${m.name} ${rt}`, m.name === name && rt === runtime, () => leave(() => openModel(m.name, rt)))
    b.append(el("span", rt, runtimeClass(rt)), el("span", `${m.name} · ${m.missing ? "file missing" : size(m.size)}`))
    return b
  }))
}

function field(k) {
  const s = settings()[k], box = el("label", label(k)), input = el(s?.type === "choice" ? "select" : "input"), error = el("small", "", "err")
  if (s?.type === "choice") {
    const all = Array.isArray(s.choices) ? s.choices : Object.keys(s.choices)
    const possible = all.filter(c => model().companions.mmproj || !(Array.isArray(s.choices) ? s.arguments : s.choices[c]).some(a => a.includes("{mmproj}")))
    if (form[k] && !possible.includes(form[k])) possible.push(form[k]) // shown, so that it can be put right
    input.append(...["", ...possible].map(c => { const o = el("option", c || "default"); o.value = c; return o }))
  } else input.placeholder = show(k, "")
  input.id = "f-" + k; error.id = "e-" + k
  input.setAttribute("aria-describedby", error.id)
  input.oninput = () => { form[k] = input.value; mark(); clearTimeout(timer); timer = setTimeout(check, 200) }
  if (k === EXTRA) box.className = "wide"
  box.append(input, error)
  return box
}

// The fields are only built again when there are other ones, so that typing is never interrupted
function drawFields() {
  const now = JSON.stringify([name, runtime, settings(), model().companions, Object.keys(form)])
  if (now !== drawn) {
    drawn = now
    const all = Map.groupBy(Object.keys(form), k => settings()[k]?.group === "answers" ? "answers" : "loading")
    $("fields").replaceChildren(...["loading", "answers"].filter(g => all.has(g)).map(g => {
      const group = el("div", undefined, "group"), fields = el("div", undefined, "fields")
      fields.append(...all.get(g).map(field))
      group.append(el("h3", g[0].toUpperCase() + g.slice(1)), fields)
      return group
    }))
  }
  for (const k of Object.keys(form)) if ($("f-" + k).value !== form[k]) $("f-" + k).value = form[k]
}

function drawVersions() {
  const list = versions()
  $("versions").replaceChildren(...list.map((v, i) => {
    const b = pressed(el("button"), "version " + v.name, v === open(), () => leave(() => openModel(name, runtime, v.name)))
    if (isOn(model()) && state.version === v.name) b.append(el("span", state.state, "tag"))
    b.append(el("strong", v.name), el("span", " v" + (i + 1), "dim"))
    if (i) {
      const ul = el("ul")
      ul.append(...compare(values(list[i - 1]), values(v)).map(([, line]) => el("li", line)))
      b.append(ul)
    }
    return b
  }).reverse())
  if (!list.length) $("versions").append(el("span", "No version for this runtime yet. Save these settings to make the first one.", "dim"))
  $("rename").disabled = !list.length
}

function drawHarness() {
  const pi = data.harnesses.pi, m = model(), h = m.harness, card = el("div", undefined, "harness"), ul = el("ul"), line = t => ul.append(el("li", t))
  const [tag, cls, action] = !h.in ? h.linked ? ["not in Pi yet", "stale", "Add to Pi"] : ["not added", "none", "Add to Pi"]
    : !h.linked ? ["not synced", "stale", "Sync with Pi"] : h.differences.length ? ["out of date", "stale", "Update"] : ["matches", "", ""]
  card.append(el("span", pi.error ? "can't be read" : tag, "tag " + (pi.error ? "stale" : cls)), el("strong", "Pi"))
  if (pi.error) line(pi.error)
  else if (!h.in) line("Pi doesn't know this model yet.")
  else {
    if (!h.linked) line("Pi has this model, but Syncyard doesn't keep it up to date.")
    h.differences.forEach(d => line(difference(d)))
    const now = (m.versions.find(v => v.name === m.current) ?? m.versions.at(-1)).told, next = open()?.told ?? now
    const later = [["port", "Port"], ["context", "Context"], ["images", "Images"]].filter(([k]) => now[k] !== next[k])
      .map(([k, name]) => difference({ field: name, from: now[k], to: next[k] }))
    if (h.linked && later.length) line("Starting this version changes Pi. " + later.join(", "))
    else if (h.linked) line("Kept right each time you start this model. Pi keeps its own temperature and thinking settings.")
  }
  card.append(ul)
  if (action && !pi.error) {
    const b = el("button", action)
    b.dataset.key = "pi"
    b.onclick = () => act(() => api("harness/put", { model: name }))
    card.append(b)
  }
  $("harnesses").replaceChildren(card)
}

// The command as a shell would take it, one option on each line
const written = argv => argv.map((a, i) => (i ? a.startsWith("-") ? " \\\n  " : " " : "") + quote(a)).join("")

// Colours, error texts and buttons that follow every keystroke
function mark() {
  const changed = changes().map(([k]) => k), why = blocked(), none = !versions().length
  for (const k of Object.keys(form)) {
    const input = $("f-" + k)
    if (!input) return // the fields are about to be built
    input.parentElement.classList.toggle("changed", changed.includes(k))
    input.setAttribute("aria-invalid", !!errors[k])
    $("e-" + k).textContent = errors[k] ?? ""
  }
  const unsaved = changed.length > 0 || none, current = !unsaved && isOn(model()) && state.version === open().name && !state.older
  $("name").hidden = !unsaved
  $("undo").disabled = !changed.length
  $("save").disabled = busy || !unsaved || !!why
  $("cmd").textContent = written(command)
  $("start").textContent = current ? state.state === "loading" ? "Loading" : "Running" : unsaved ? "Save and start" : "Start"
  $("start").disabled = busy || current || model().missing || !!why || state.state === "loading"
  $("hint").textContent = model().missing ? "The file is missing, so this model can't start." : why
    || (!current && state.state === "running" ? `Starting stops ${state.title} on ${state.runtime}.` : "")
}

$("search").oninput = drawList
$("name").oninput = mark
$("undo").onclick = undo
$("save").onclick = save
$("start").onclick = () => once(async () => {
  if ((changes().length || !versions().length) && !await saveNow()) return false
  return act(() => api("start", { model: name, version }))
})
$("rename").onclick = async () => {
  const old = open().name
  await askText("Rename this version", "Rename", old, async wanted => {
    if (!wanted) throw new Error("Type a name.")
    if (model().versions.some(v => v.name !== old && v.name.toLowerCase() === wanted.toLowerCase())) throw new Error("Another version already has that name.")
    await api("versions/rename", { model: name, old, new: wanted })
    version = wanted
  })
  refresh()
}

register("models", { draw, dirty, blocked, save, undo })
