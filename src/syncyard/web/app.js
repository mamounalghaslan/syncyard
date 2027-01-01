// What all pages share: the API, the tabs, the questions, and the bar with the running model.

export const $ = id => document.getElementById(id)
export let data = null // the last /api/overview
export let state = null // the last /api/state

export function el(tag, text, cls) {
  const e = document.createElement(tag)
  if (text !== undefined) e.textContent = text
  if (cls) e.className = cls
  return e
}

export async function api(path, body) {
  let response
  try {
    response = await fetch("/api/" + path, body === undefined ? {} : { method: "POST", headers: { "X-Syncyard": "1" }, body: JSON.stringify(body) })
  } catch {
    throw new Error("Syncyard isn't answering. Its service may have stopped.")
  }
  const answer = await response.json()
  if (!response.ok) throw new Error(answer.error)
  return answer
}

// ---- How things are written

export const runtimeClass = name => "rt-" + Math.max(0, Object.keys(data.runtimes).indexOf(name)) % 6
export const size = bytes => bytes >= 1e9 ? (bytes / 1e9).toFixed(1) + " GB" : Math.ceil(bytes / 1e6) + " MB"
export const several = (n, what) => `${n.toLocaleString("en")} ${what}${n === 1 ? "" : "s"}`
export const quote = argument => /^[\w@%+=:,./-]+$/.test(argument) ? argument : "'" + argument.replaceAll("'", "'\"'\"'") + "'"
const told = v => v === true ? "on" : v === false ? "off" : v
// A port is a name, not an amount, so it gets no comma
export const difference = d => `${d.field}: ${[d.from, d.to].map(v => d.field === "Port" || typeof v !== "number" ? told(v) : v.toLocaleString("en")).join(" → ")}`

// ---- Questions

let asked // answers the question that is open

// buttons: [answer, label, class, disabled]. Escape answers "stay", and so does another question that takes its place.
export function ask(title, text, buttons, input) {
  const d = $("ask")
  asked?.("stay")
  $("askTitle").textContent = title; $("askText").textContent = text
  $("askInput").hidden = input === undefined; $("askInput").value = input ?? ""
  return new Promise(done => {
    const finish = asked = a => { asked = undefined; d.close(); done(a) }
    $("askButtons").replaceChildren(...buttons.map(([a, label, cls, off]) => {
      const b = el("button", label, cls)
      b.disabled = !!off
      b.onclick = e => { e.preventDefault(); finish(a) }
      return b
    }))
    d.oncancel = e => { e.preventDefault(); finish("stay") }
    d.showModal()
  })
}

// Keeps asking for a text until `use` accepts it; an error it throws is shown above the box
export async function askText(title, label, value, use, text = "") {
  for (;;) {
    if (await ask(title, text, [["ok", label, "primary"], ["stay", "Cancel"]], value) !== "ok") return
    value = $("askInput").value.trim()
    try { return await use(value) } catch (e) { text = e.message }
  }
}

export const openFolders = () => document.dispatchEvent(new Event("folders"))

// Do something the user asked for, show why if it fails, then show how things are now
export async function act(action) {
  let worked = true
  try { await action() } catch (e) { worked = false; await ask("That didn't work", e.message, [["ok", "OK", "primary"]]) }
  await refresh()
  return worked
}

// ---- Pages

const pages = {}
let page = "models"

// draw() shows the latest data, and look() what may change every second. dirty() lists unsaved changes, blocked() says why they can't be saved, save() answers whether it worked.
export function register(name, { draw = () => {}, look = () => {}, dirty = () => [], blocked = () => "", save = async () => true, undo = () => {} }) {
  pages[name] = { draw, look, dirty, blocked, save, undo }
}

export function setPage(name) {
  page = name
  for (const p of Object.keys(pages)) $(p + "Page").hidden = p !== name
  document.querySelectorAll("#tabs button").forEach(b => b.setAttribute("aria-pressed", b.dataset.page === name))
  draw()
}

// Run `go`, but first ask about unsaved changes
export async function leave(go) {
  const p = pages[page], changes = p.dirty()
  if (changes.length) {
    const why = p.blocked()
    const answer = await ask("Leave without saving?", changes.join("\n") + (why ? "\n\n" + why : ""),
      [["save", "Save and continue", "primary", why], ["discard", "Discard changes", "danger"], ["stay", "Keep editing"]])
    if (answer === "stay" || answer === "save" && !await p.save()) return
    if (answer === "discard") p.undo()
  }
  go()
}

export const focusOn = key => [...document.querySelectorAll("[data-key]")].find(e => e.dataset.key === key)?.focus()

// Redrawing replaces buttons, so give the keyboard its place back
export function keepFocus(redraw) {
  const key = document.activeElement?.dataset.key
  redraw()
  if (key && document.activeElement?.dataset.key !== key) focusOn(key)
}

const draw = () => keepFocus(pages[page].draw)

// ---- The running model

const RESTORE = "This replaces your setup file with the last one that worked. The broken one is kept in Syncyard's backups."

function drawNotice(offline) {
  const box = $("notice"), buttons = [], unread = data?.modelDirectories.filter(d => d.error) ?? []
  let text = ""
  if (offline) text = offline
  else if (state.configError) {
    text = (state.canRestore ? "The setup file has a mistake, so Syncyard uses the last one that worked and saves nothing."
      : "The setup file has a mistake. Once it is fixed, Syncyard goes on by itself.") + "\n" + state.configError
    const b = el("button", "Restore last good file")
    b.onclick = async () => await ask("Restore the last good file?", RESTORE, [["ok", "Restore", "primary"], ["stay", "Cancel"]]) === "ok" && act(() => api("config/restore", {}))
    if (state.canRestore) buttons.push(b)
  } else {
    text = [...unread.map(d => `${d.path}: ${d.error}`), state.notice, data?.harnesses.pi.lostDefault].filter(Boolean).join("\n")
    const b = el("button", "Folders")
    b.onclick = openFolders
    if (unread.length) buttons.push(b)
  }
  box.hidden = !text
  if (box.firstChild?.textContent !== text || box.children.length !== buttons.length + 1) box.replaceChildren(el("span", text), ...buttons)
}

function drawNow() {
  const s = state, at = `${s.runtime} :${s.port} · ${s.version}`
  const waited = Math.max(0, Math.round(Date.now() / 1000 - s.since))
  $("dot").className = "dot " + s.state
  $("nowName").textContent = s.state === "off" ? "No model is running" : s.title || "Another program"
  $("nowName").disabled = !["loading", "running", "failed"].includes(s.state) || !data.models.some(m => m.name === s.model)
  $("nowInfo").textContent = {
    off: "Load one from its card",
    loading: `Loading ${s.progress === null ? "" : Math.floor(s.progress * 100) + "% "}on ${at} · ${waited < 60 ? waited + " s" : Math.floor(waited / 60) + " min " + waited % 60 + " s"}`,
    running: (s.older ? "Running on older settings · " : "") + "On " + at,
    failed: `Failed on ${at}`,
    outside: `Running on port ${s.port}, but Syncyard didn't start it. Stop it where you started it.`
  }[s.state]
  const part = s.progress === null ? null : Math.floor(s.progress * 100)
  $("loadBar").hidden = part === null
  if (part !== null) {
    $("loadBar").setAttribute("aria-valuenow", part)
    $("loadBar").firstChild.style.width = part + "%"
  }
  $("log").hidden = s.state !== "failed"
  const log = s.log.join("\n") || "It left no message."
  if ($("log").textContent !== log) { $("log").textContent = log; $("log").scrollTop = $("log").scrollHeight }
  $("restart").hidden = !s.canRestart
  $("restart").textContent = s.state === "failed" ? "Try again" : "Restart"
  $("chat").disabled = s.state !== "running"
  $("stop").disabled = s.state === "off" || s.state === "outside"
  $("stop").textContent = s.state === "failed" ? "Dismiss" : "Unload"
  $("gpu").hidden = !s.gpu
  if (s.gpu) {
    $("vramText").textContent = `VRAM ${(s.gpu.used / 1024).toFixed(1)} / ${(s.gpu.total / 1024).toFixed(1)} GiB`
    $("vramBar").style.width = 100 * s.gpu.used / s.gpu.total + "%"
  }
}

$("stop").onclick = () => act(() => api("stop", {}))
$("restart").onclick = async () => {
  $("restart").disabled = true
  await act(() => api("start", { model: state.model, version: state.version }))
  $("restart").disabled = false
}
$("chat").onclick = () => window.open(`http://127.0.0.1:${state.port}${state.page}`, "_blank", "noopener")

// ---- Keeping up

let shown = "" // what the page was last drawn from
let turn = 0, newest
let theme // whose colours the page has

// The old colours stay until the new ones are here
function wear() {
  if (theme !== undefined && theme !== state.theme) {
    const old = document.querySelectorAll('link[href^="theme.css"]'), link = el("link")
    link.rel = "stylesheet"; link.href = "theme.css?" + state.theme
    link.onload = () => old.forEach(l => l.remove())
    old[old.length - 1].after(link)
  }
  theme = state.theme
}

// Done once the page shows things as they are now, or newer. If another look overtakes this one, that one counts.
export function refresh() {
  return newest = look(++turn)
}

async function look(mine) {
  try {
    const latest = await api("state")
    const overview = !data || latest.revision !== state?.revision ? await api("overview") : data
    if (mine !== turn) return newest
    state = latest; data = overview
  } catch (e) {
    if (mine !== turn) return newest
    return drawNotice(e.message)
  }
  wear()
  drawNotice()
  drawNow()
  const now = [state.revision, state.state, state.model, state.version, state.older].join("\n")
  if (!shown) begin()
  else if (now !== shown) draw()
  shown = now
  pages[page].look()
  document.dispatchEvent(new Event("looked"))
}

function begin() {
  setPage(page)
  if (!data.modelDirectories.length && !state.configError) openFolders()
}

async function follow() {
  // One look that goes wrong must not be the last one
  try { if (!document.hidden) await refresh() } catch (e) { console.error(e) }
  setTimeout(follow, 1000)
}

const rescan = () => document.hidden || api("rescan", {}).catch(() => {}) // if Syncyard is gone, refresh says so

$("tabs").onclick = e => { const p = e.target.dataset.page; if (p && p !== page) leave(() => setPage(p)) }
window.addEventListener("beforeunload", e => { if (pages[page].dirty().length) e.preventDefault() })
document.addEventListener("visibilitychange", rescan)
setInterval(rescan, 30000)

function drawAbout() {
  $("a-path").textContent = data.configFile
  for (const i of [0, 1]) { // the diagram has room for two of them
    const [name, r] = Object.entries(data.runtimes)[i] ?? []
    $("map-runtime-" + i).textContent = name ? `${name} :${r.port}` : "any you add"
    $("map-files-" + i).textContent = name ? r.opens[0].replace(/^\*/, "") + " files" : "other formats"
  }
}
register("about", { draw: drawAbout })

// The other pages have registered by now
document.addEventListener("DOMContentLoaded", async () => {
  await follow()
  rescan()
})
