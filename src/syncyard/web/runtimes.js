// The Runtimes page: where each runtime is and which port it uses, and adding one.
import { $, act, api, data, el, refresh, register, runtimeClass } from "./app.js"

const LABEL = { program: "Program", port: "Port" }
let form = {}, base = {} // "0 program": text, by the runtime's place in the list
let names = []

const now = () => Object.fromEntries(Object.values(data.runtimes).flatMap((r, i) => [[`${i} program`, r.program], [`${i} port`, String(r.port)]]))
const typed = () => Object.keys(base).filter(k => form[k] !== base[k])
const whole = text => /^\d+$/.test(text.trim())
const problem = k => k.endsWith("port") ? whole(form[k]) ? "" : "Must be a whole number" : form[k].trim() ? "" : "Needs a program"
const label = k => `${names[k.split(" ")[0]]}, ${LABEL[k.split(" ")[1]].toLowerCase()}`

const dirty = () => typed().map(k => `${label(k)}: ${base[k]} → ${form[k]}`)
const blocked = () => { const wrong = Object.keys(form).filter(problem); return wrong.length ? "Fix first: " + wrong.map(label).join("; ") : "" }

const save = () => act(async () => {
  for (const i of new Set(typed().map(k => k.split(" ")[0])))
    await api("runtimes", { name: names[i], program: form[`${i} program`], port: Number(form[`${i} port`]) })
  await refresh()
})

function undo() {
  form = { ...base }
  draw()
}

function mark() {
  const changed = typed(), why = blocked()
  for (const k of Object.keys(form)) {
    const input = $("r-" + k.replace(" ", "-")), error = problem(k)
    if (input.value !== form[k]) input.value = form[k]
    input.parentElement.classList.toggle("changed", changed.includes(k))
    input.setAttribute("aria-invalid", !!error)
    input.nextSibling.textContent = error
  }
  $("r-undo").disabled = !changed.length
  $("r-save").disabled = !changed.length || !!why
  $("r-hint").textContent = changed.length ? why : "A port change reaches Pi when you start the model or press Update."
}

function field(k) {
  const box = el("label", LABEL[k.split(" ")[1]]), input = el("input")
  input.id = "r-" + k.replace(" ", "-")
  input.oninput = () => { form[k] = input.value; mark() }
  box.append(input, el("small", "", "err"))
  return box
}

function draw() {
  // What was typed stays, as long as the runtimes are the same ones
  const same = names.join("\n") === Object.keys(data.runtimes).join("\n"), kept = same ? typed().map(k => [k, form[k]]) : []
  names = Object.keys(data.runtimes)
  base = now()
  form = { ...base, ...Object.fromEntries(kept) }
  if (!same) $("r-list").replaceChildren(...names.map((name, i) => {
    const group = el("div", undefined, "group"), head = el("h3"), fields = el("div", undefined, "fields two")
    head.append(el("span", name, runtimeClass(name)), el("span"))
    fields.append(field(`${i} program`), field(`${i} port`))
    group.append(head, fields, el("small", "This program wasn't found. Install it, or write its full path.", "err"))
    return group
  }))
  names.forEach((name, i) => {
    const r = data.runtimes[name], [head, , missing] = $("r-list").children[i].children
    head.lastChild.textContent = ` · opens ${r.opens.join(", ")}${r.versionText ? " · " + r.versionText : ""}`
    missing.hidden = r.programFound
  })
  mark()
}

// ---- Add runtime

const NEW = ["name", "command", "port", "opens", "ready"]

$("r-add").onclick = () => {
  NEW.forEach(k => { $("n-" + k).value = k === "ready" ? "/health" : "" })
  $("n-error").textContent = ""
  $("addRuntime").showModal()
}
$("n-cancel").onclick = () => $("addRuntime").close()
$("addRuntime").onsubmit = async e => {
  e.preventDefault()
  const given = Object.fromEntries(NEW.map(k => [k, $("n-" + k).value]))
  try {
    if (!whole(given.port)) throw new Error("The port must be a whole number.")
    await api("runtimes/add", { ...given, port: Number(given.port) })
  } catch (error) {
    $("n-error").textContent = error.message
    return
  }
  $("addRuntime").close()
  refresh()
}

$("r-save").onclick = save
$("r-undo").onclick = undo

register("runtimes", { draw, dirty, blocked, save, undo })
