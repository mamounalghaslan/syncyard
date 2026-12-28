// The dialog with the model folders: what is in each, and adding, changing and removing them.
import { $, act, api, ask, askText, data, el, keepFocus, refresh, several } from "./app.js"

const REMOVE = "Its cards leave this page. Their versions and what Pi has stay, and the cards come back when you add the folder again. Nothing on disk is touched."
let drawn // the overview that the list was drawn from
let busy = false

function draw() {
  drawn = data
  const folders = data.modelDirectories
  $("fo-title").textContent = folders.length ? "Model folders" : "Where are your models?"
  $("fo-refresh").hidden = !folders.length
  $("fo-list").replaceChildren(...folders.map(drawFolder))
  const more = []
  if (data.downloading) more.push(`${several(data.downloading, "file")} ${data.downloading === 1 ? "is" : "are"} still arriving.`)
  if (data.unopened) more.push(`No runtime opens ${several(data.unopened, "file")}.`)
  $("fo-more").textContent = more.join(" ")
}

function drawFolder({ path, error, drive }) {
  const row = el("div", undefined, "folder"), text = el("div")
  const titles = new Set(data.models.filter(m => m.folder === path).map(m => m.title))
  const where = drive ? ` · ${drive.mounted ? "" : "not "}mounted at ${drive.point}` : ""
  text.append(el("div", path), el("div", error || several(titles.size, "model") + where, error ? "bad" : "dim"))
  const button = (label, go) => {
    const b = el("button", label)
    b.type = "button"
    b.dataset.key = `${label} ${path}`
    b.onclick = go
    return b
  }
  row.append(text, button("Change", () => change(path)), button("Remove", () => remove(path)))
  return row
}

async function change(path) {
  await askText("Where is this folder now?", "Change", path, wanted => api("model-directories/change", { old: path, new: wanted }),
    "If you moved or renamed it, write its new full path. Its models keep their versions.")
  await refresh()
}

async function remove(path) {
  if (await ask("Stop looking in this folder?", path + "\n\n" + REMOVE, [["ok", "Remove", "danger"], ["stay", "Cancel"]]) === "ok")
    await act(() => api("model-directories/remove", { path }))
}

// Answers whether it worked
async function add() {
  if (busy) return false
  busy = true
  try {
    await api("model-directories/add", { path: $("fo-path").value.trim() })
  } catch (e) {
    $("fo-error").textContent = e.message
    return false
  } finally { busy = false }
  $("fo-path").value = $("fo-error").textContent = ""
  $("fo-path").focus()
  await refresh()
  return true
}

// The page also does this by itself now and then; this is for not waiting, so it says when it is done
let reading = false
$("fo-refresh").onclick = async () => {
  if (reading) return
  reading = true
  $("fo-read").textContent = "Reading…"
  let said
  try {
    await api("rescan", {})
    said = "Read at " + new Date().toLocaleTimeString("en-GB")
  } catch (e) { said = e.message }
  await refresh()
  $("fo-read").textContent = said
  reading = false
}

document.addEventListener("folders", () => {
  $("fo-path").value = $("fo-error").textContent = $("fo-read").textContent = ""
  draw()
  if (!$("folders").open) $("folders").showModal()
  $("fo-path").focus()
})
document.addEventListener("looked", () => { if ($("folders").open && data !== drawn) keepFocus(draw) })
$("folders").onsubmit = e => { e.preventDefault(); add() }
$("fo-path").oninput = () => { $("fo-error").textContent = "" }
// A path that was typed but not added yet is meant to be added
$("fo-done").onclick = async () => { if (!$("fo-path").value.trim() || await add()) $("folders").close() }
