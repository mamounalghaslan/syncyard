// The open card of the Models page: the settings of one model, its versions, and what a harness knows about it.
import { $, act, api, ask, askText, data, difference, el, focusOn, keepFocus, leave, quote, refresh, register, runtimeClass, setPage, size, state } from "./app.js"
import { cardOf, drawCards, drawChecked, gone, hearts, isOn, pressed, runtimesOf, star, waits } from "./cards.js"

const EXTRA = "extraArguments"
let name = "", runtime = "", version = "" // what is open, if anything; without a version, the newest
let form = {} // what is in the fields, as text
let base = {} // what it was before anyone typed
let errors = {}, command = []
let orphaned = "" // the version that what is typed belonged to, if it went away meanwhile: no other one may get it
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

function wrong() {
  const found = Object.keys(errors).filter(k => errors[k])
  return found.length ? "Fix first: " + found.map(label).join(", ") : ""
}

const blocked = () => orphaned ? `"${orphaned}" was renamed or deleted meanwhile. Save your changes as new, or undo them.` : wrong()

// While something is being saved or started, pressing again does nothing
let busy = false

async function once(action) {
  if (busy) return false
  busy = true
  mark()
  try { return await action() } finally { busy = false; mark() }
}

const taken = wanted => model().versions.some(v => v.name.toLowerCase() === wanted.toLowerCase())

// Without a version for this runtime there is nothing to change in place
const saveNow = () => act(async () => {
  if (versions().length) await api("versions/update", { ...typed(), name: open().name })
  else version = (await api("versions", { ...typed(), name: "" })).name
  await refresh()
  undo()
})
const save = () => once(saveNow)

const saveNew = () => once(() => askText("Save as a new version", "Save", "", async wanted => {
  if (taken(wanted)) throw new Error(`There is already a version called "${wanted}".`)
  version = (await api("versions", { ...typed(), name: wanted })).name
  await refresh()
  undo()
}, "Give it a name, or leave it empty to get one such as Version 2."))

async function remove() {
  const gone = open().name, lost = dirty()
  const text = "Its settings are gone for good. The model's file stays." + (lost.length ? "\n\nThese unsaved changes go too:\n" + lost.join("\n") : "")
  if (await ask(`Delete ${gone}?`, text, [["delete", "Delete", "danger"], ["stay", "Cancel"]]) !== "delete") return
  await act(async () => {
    await api("versions/delete", { model: name, name: gone })
    undo() // what was typed belonged to it
    version = ""
    await refresh()
    undo()
  })
}

function undo() {
  orphaned = ""
  base = values(open())
  form = { ...base }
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
  const m = data.models.find(x => x.name === n), other = n !== name
  name = n
  version = m.versions.find(x => x.name === v)?.name ?? (m.versions.find(x => x.name === m.current && (!rt || x.runtime === rt)) ?? m.versions.findLast(x => !rt || x.runtime === rt))?.name ?? ""
  runtime = rt ?? m.versions.find(x => x.name === version).runtime
  undo()
  if (other) {
    $("details").scrollTop = 0
    $("close").focus()
  }
}

export function closeModel() {
  const title = cardOf(name)?.title
  name = ""
  draw()
  focusOn("model " + title)
}

// A card was clicked: open it, or close it if it's the open one
function pick(n, rt, v) {
  const closes = !v && cardOf(name)?.files.some(m => m.name === n)
  return leave(() => closes ? closeModel() : openModel(n, rt, v))
}

function draw() {
  if (name && !model()) name = "" // hidden meanwhile, or its folder was removed
  if (name && !data.runtimes[runtime]) return openModel(name)
  $("details").hidden = $("shade").hidden = !name
  $("shelf").inert = !!name // only the popup can be used while it is open
  $("modelsPage").classList.toggle("open", !!name)
  keepFocus(drawAll)
}

function drawAll() {
  drawCards(name, pick)
  if (!name) return
  // What was typed stays; everything else follows the setup file
  const typing = compare(base, form).map(([k]) => [k, form[k]])
  if (version && open()?.name !== version) {
    if (typing.length) orphaned ||= version
    version = open()?.name ?? ""
  }
  if (!orphaned) {
    base = values(open())
    form = { ...base, ...Object.fromEntries(typing) }
  }
  $("title").textContent = model().title
  $("path").textContent = model().file
  drawRating(model().rating)
  const favorite = cardOf(name).files.some(m => m.favorite)
  star($("star"), favorite, () => setFavorite("", !favorite))
  drawFiles(); drawFields(); drawVersions(); drawHarness(); mark(); check()
}

function drawRating(rating) {
  if (!rating) return $("rating").replaceChildren("No rating: its Hugging Face page isn't known")
  const link = el("a", rating.page)
  link.href = "https://huggingface.co/" + rating.page
  link.target = "_blank"
  link.rel = "noopener noreferrer"
  $("rating").replaceChildren(hearts(rating.likes) + " on ", link)
}

function drawFiles() {
  const choices = cardOf(name).files.flatMap(m => runtimesOf(m).map(rt => [m, rt]))
  $("files").replaceChildren(...choices.map(([m, rt]) => {
    const b = pressed(el("button"), `file ${m.name} ${rt}`, m.name === name && rt === runtime, () => leave(() => openModel(m.name, rt)))
    b.append(el("span", rt, runtimeClass(rt)), el("span", `${m.name} · ${gone(m) || size(m.size)}`))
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

const setFavorite = (version, favorite) => act(() => api("favorite", { model: name, version, favorite }))

// The newest first, but before them the ones with a star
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
    const box = el("div", undefined, "ver"), mark = el("button", undefined, "star")
    mark.setAttribute("aria-label", "Favorite version " + v.name)
    box.append(b, star(mark, v.favorite, () => setFavorite(v.name, !v.favorite)))
    return [v.favorite, box]
  }).reverse().sort(([a], [b]) => b - a).map(([, box]) => box))
  if (!list.length) $("versions").append(el("span", "No version for this runtime yet. Save these settings to make the first one.", "dim"))
  $("rename").disabled = !list.length
}

function drawHarness() {
  const pi = data.harnesses.pi, m = model(), h = m.harness, card = el("div", undefined, "harness"), ul = el("ul"), line = t => ul.append(el("li", t))
  const [tag, cls, action] = !h.in ? h.linked ? ["not in Pi yet", "stale", "Add to Pi"] : ["not added", "none", "Add to Pi"]
    : !h.linked ? ["not synced", "stale", "Sync with Pi"] : h.differences.length ? ["out of date", "stale", "Update"] : ["matches", "", ""]
  card.append(el("span", pi.error ? "can't be read" : tag, "tag " + (pi.error ? "stale" : cls)), el("strong", "Pi"))
  if (pi.error) line(pi.error)
  else if (!h.in) line("Pi doesn't know this model yet." + (waits(name) ? " It runs on older settings: restart it before you add it." : ""))
  else {
    if (!h.linked) line("Pi has this model, but Syncyard doesn't keep it up to date.")
    h.differences.forEach(d => line(difference(d)))
    const now = (m.versions.find(v => v.name === m.current) ?? m.versions.at(-1)).told, next = open()?.told ?? now
    const later = [["port", "Port"], ["context", "Context"], ["images", "Images"]].filter(([k]) => now[k] !== next[k] && !now.guessed.includes(k) && !next.guessed.includes(k))
      .map(([k, name]) => difference({ field: name, from: now[k], to: next[k] }))
    if (waits(name)) line(`It still runs on older settings. Restart it, and Pi gets the new ones${h.linked ? " by itself" : " when you sync"}.`)
    else if (h.linked && later.length) line("Loading this version changes Pi. " + later.join(", "))
    else if (h.linked) line("Kept right each time you load this model. Pi keeps its own temperature and thinking settings.")
  }
  card.append(ul)
  if (action && !pi.error) {
    const b = el("button", action)
    b.dataset.key = "pi"
    b.disabled = waits(name)
    b.onclick = () => act(() => api("harness/put", { model: name }))
    card.append(b)
  }
  $("harnesses").replaceChildren(card)
}

// The command as a shell would take it, one option on each line
const written = argv => argv.map((a, i) => (i ? a.startsWith("-") ? " \\\n  " : " " : "") + quote(a)).join("")

const unsaved = () => changes().length > 0 || !versions().length
// The version that is open is the one that loads or runs
const current = () => !unsaved() && isOn(model()) && state.version === open().name && !state.older

// Colours, error texts and buttons that follow every keystroke
function mark() {
  if (!model()) return // closed meanwhile
  const changed = changes().map(([k]) => k), why = blocked(), on = current()
  for (const k of Object.keys(form)) {
    const input = $("f-" + k)
    if (!input) return // the fields are about to be built
    input.parentElement.classList.toggle("changed", changed.includes(k))
    input.setAttribute("aria-invalid", !!errors[k])
    $("e-" + k).textContent = errors[k] ?? ""
  }
  const inUse = isOn(model()) && state.version === open()?.name, only = model().versions.length < 2
  $("delete").disabled = busy || !versions().length || only || inUse
  $("delete").title = inUse ? "Unload it first" : only ? "A model needs at least one version" : ""
  $("saveNew").disabled = busy || !!wrong()
  $("undo").disabled = !changed.length
  $("save").disabled = busy || !unsaved() || !!why
  $("cmd").textContent = written(command)
  $("start").textContent = on ? state.state === "loading" ? "Loading" : "Unload" : unsaved() ? "Save and load" : "Load"
  $("start").disabled = busy || state.state === "loading" || !on && (model().missing || !!why)
  $("hint").textContent = on ? "" : model().away ? `Its folder isn't connected, so this model can't be loaded: ${model().folder}`
    : model().missing ? "The file is missing, so this model can't be loaded." : why
    || (state.state === "running" ? `Loading it unloads ${state.title} from ${state.runtime}.` : "")
}

$("close").onclick = $("shade").onclick = () => leave(closeModel)
$("nowName").onclick = () => leave(() => { setPage("models"); openModel(state.model, undefined, state.version) })
document.addEventListener("keydown", e => {
  if (e.key !== "Escape" || !name || $("modelsPage").hidden || document.querySelector("dialog[open]") || e.target.type === "search" && e.target.value) return
  e.preventDefault() // or it would also close the question that this may ask
  leave(closeModel)
})
$("undo").onclick = undo
$("save").onclick = save
$("saveNew").onclick = saveNew
$("delete").onclick = () => once(remove)
$("start").onclick = () => once(async () => {
  if (current()) return act(() => api("stop", {}))
  if (unsaved() && !await saveNow()) return false
  return act(() => api("start", { model: name, version }))
})
$("rename").onclick = async () => {
  const old = open().name
  await askText("Rename this version", "Rename", old, async wanted => {
    if (!wanted) throw new Error("Type a name.")
    if (wanted.toLowerCase() !== old.toLowerCase() && taken(wanted)) throw new Error("Another version already has that name.")
    await api("versions/rename", { model: name, old, new: wanted })
    version = wanted
    if (orphaned === old) orphaned = "" // a look that came first saw only that the old name was gone
  })
  await refresh()
  draw()
}

register("models", { draw, look: drawChecked, dirty, blocked, save, undo })
