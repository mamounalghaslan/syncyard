// The Runtimes page: where each runtime is and which port it uses, and adding one.
import { $, act, api, data, el, refresh, register, runtimeClass } from "./app.js"

const LABEL = { program: "Program", port: "Port" }
let form = {}, base = {} // "name port": text
let drawn = "" // the runtimes the fields were built for

const split = k => [k.slice(0, k.lastIndexOf(" ")), k.slice(k.lastIndexOf(" ") + 1)]
const now = () => Object.fromEntries(Object.entries(data.runtimes).flatMap(([name, r]) => [[name + " program", r.program], [name + " port", String(r.port)]]))
const typed = () => Object.keys(base).filter(k => form[k] !== base[k])
const whole = text => /^\d+$/.test(text.trim())
const problem = k => split(k)[1] === "port" ? whole(form[k]) ? "" : "Must be a whole number" : form[k].trim() ? "" : "Needs a program"
const label = k => `${split(k)[0]}, ${split(k)[1]}`
const input = k => $(`r-${Object.keys(data.runtimes).indexOf(split(k)[0])}-${split(k)[1]}`)

const dirty = () => typed().map(k => `${label(k)}: ${base[k]} → ${form[k]}`)
const blocked = () => { const wrong = Object.keys(form).filter(problem); return wrong.length ? "Fix first: " + wrong.map(label).join("; ") : "" }

const save = () => act(async () => {
  for (const name of new Set(typed().map(k => split(k)[0])))
    await api("runtimes", { name, program: form[name + " program"], port: Number(form[name + " port"]) })
})

function undo() {
  form = { ...base }
  draw()
}

function mark() {
  const changed = typed(), why = blocked()
  for (const k of Object.keys(form)) {
    const box = input(k), error = problem(k)
    if (box.value !== form[k]) box.value = form[k]
    box.parentElement.classList.toggle("changed", changed.includes(k))
    box.setAttribute("aria-invalid", !!error)
    box.nextSibling.textContent = error
  }
  $("r-undo").disabled = !changed.length
  $("r-save").disabled = !changed.length || !!why
  $("r-hint").textContent = changed.length ? why : "Program is everything before the first option, such as llama serve or llama-server. A port change reaches Pi when you start the model or press Update."
}

function field(k, id) {
  const box = el("label", LABEL[split(k)[1]]), text = el("input")
  text.id = id
  text.oninput = () => { form[k] = text.value; mark() }
  box.append(text, el("small", "", "err"))
  return box
}

function draw() {
  // What was typed stays, as long as its runtime is there
  const kept = typed().map(k => [k, form[k]]), names = Object.keys(data.runtimes)
  base = now()
  form = { ...base, ...Object.fromEntries(kept.filter(([k]) => k in base)) }
  if (names.join("\n") !== drawn) {
    drawn = names.join("\n")
    $("r-list").replaceChildren(...names.map((name, i) => {
      const group = el("div", undefined, "group"), head = el("h3"), fields = el("div", undefined, "fields two")
      head.append(el("span", name, runtimeClass(name)), el("span"))
      fields.append(field(name + " program", `r-${i}-program`), field(name + " port", `r-${i}-port`))
      group.append(head, fields, el("small", "This program wasn't found. Install it, or write its full path.", "err"))
      return group
    }))
  }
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
