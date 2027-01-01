# Syncyard's API

This is for programs that use Syncyard's backend, such as another page or a status-bar widget. Everything the page does, it does through these addresses.

The base address is `http://127.0.0.1:9930`, or the port given with `--port`. To serve the API without the page, run `syncyard --no-page`, or `syncyard install --no-page` for the service.

```sh
curl http://127.0.0.1:9930/api/state
curl -H "X-Syncyard: 1" -d '{"model": "my-model", "version": "Starting settings"}' http://127.0.0.1:9930/api/start
```

## Who may call

- **This PC only.** Syncyard listens on 127.0.0.1.
- **The account that runs Syncyard only.** A request from any other account is refused, also one from root.
- **`Host`** must be `127.0.0.1:<port>` or `localhost:<port>`.
- **`Origin`**, if sent, must be `http://127.0.0.1:<port>` or `http://localhost:<port>`.
- **`X-Syncyard`** must be sent with every change, that is with every `POST`. Any value that isn't empty will do.

So a web page served from another address can't use the API from the browser, and Syncyard sends no CORS headers. Such a page needs a server of its own on this PC, run by the same account, that passes the requests on with the right `Host` and without `Origin`.

## Requests and errors

Read with `GET`: there are two addresses, `/api/state` and `/api/overview`. Change with `POST`: all the others. A `POST` body is a JSON object of at most 1,000,000 bytes, sent with `Content-Length`. Every field listed for an address is required, with the type shown. Other fields are ignored. An address that takes no fields needs no body.

A good answer has status 200 and a JSON object. Most changes answer `{}`. An error has another status and this body:

```json
{"error": "There is no model called my-model."}
```

| Status | Meaning |
|---|---|
| 400 | It can't be done, or the request wasn't understood. `error` says why. |
| 403 | The caller isn't allowed. See above. |
| 404 | There is no such address. |
| 413 | The body is too large. |
| 500 | Something unexpected. Syncyard's log has the details. |

`error` is a sentence for people, sometimes several lines. Show it; don't read meaning into its words.

Only `GET` and `POST` are answered this way. Any other method gets status 501 with a short HTML page, not a JSON object.

While the setup file has a mistake, every change that would save to it is refused, apart from `/api/config/restore`.

## What you may rely on

You may rely on the addresses, the fields they take, and the answer fields named in this document. A later version may add fields, so ignore those you don't know.

These hold text for people, and the wording may change: `error` (also the one in `ratings`), `notice`, `configError`, `note`, `lostDefault`, `versionText` and `log`. Runtime descriptions, versions and settings come from the setup file; [its schema](../src/syncyard/syncyard.schema.json) describes them.

Syncyard looks at the model folders only when asked: by `/api/rescan`, and when a model is started, a folder is added, changed or removed, or a runtime is added. Editing the setup file by hand doesn't make it look. The page asks every 30 seconds. A program that shows the models should call `/api/rescan` when it begins, and now and then after that.

## `/api/state`

`GET`. What is running now. It is meant to be asked often; the page asks every second.

Asking for the GPU's memory keeps an NVIDIA card awake. A program that only wants to know what runs should ask for `/api/state?gpu=no`; `gpu` is then `null`.

| Field | Meaning |
|---|---|
| `state` | `off`, `loading`, `running`, `failed` or `outside`. See below. |
| `model` | The model's name. `""` when there is none. |
| `title` | The name to show. |
| `version` | The saved version that was started. `""` when `off` or `outside`. |
| `runtime` | The runtime's name. `""` when `off`. |
| `port` | The model server's port. 0 when `off`. |
| `page` | The address, on that port, of the running runtime's own page, such as `/`. |
| `since` | When the server was started, in seconds since 1970. A number that can have a fraction. 0 when `off` or `outside`. |
| `context` | The context of the running or loading version. 0 when nothing of Syncyard's runs, when it can't be told, or when the version was edited since it was started. A version that leaves the context empty counts the model file's own, or else a default. |
| `older` | The server runs settings that are no longer the saved ones: the version or its runtime was edited, or the version is gone. |
| `canRestart` | `/api/start` with this `model` and `version` would apply the saved settings (`older`) or try again (`failed`). |
| `log` | The server's last lines, at most 20, when `failed`. Otherwise empty. |
| `frontend` | Whether Syncyard serves its own page. `false` with `--no-page`. |
| `progress` | How much of the model is loaded, from 0 to 0.99, while `loading`. Otherwise `null`, and also when it can't be told. It never goes back during one load. |
| `gpu` | `{"used": …, "total": …}` in MiB over all NVIDIA cards, or `null`. |
| `theme` | A text that changes when the page's colours do, which on Omarchy are the theme's. `""` when there is no theme to follow. The page then has its own colours. |
| `notice` | A sentence about something Syncyard couldn't do by itself, or `null`: when a model became ready, Pi wasn't updated or the result couldn't be saved; or a rescan couldn't add new models. It stays until a model is started or stopped, or Syncyard restarts. |
| `configError` | What is wrong with the setup file, or `null`. Syncyard then uses the last one that worked, or an empty setup with the included runtimes if none ever did. |
| `canRestore` | There is a setup that worked, for `/api/config/restore`. |
| `ratings` | How the check for ratings goes: `checking` (which model it is at, counted from 1) and `of` (how many), both 0 when none is going on; `checked`, when one last reached its end, in seconds since 1970, or 0; and `error`, why the last one stopped, or `""`. |
| `revision` | A number that changes when `/api/overview` is worth asking again. Compare it only for being the same. |

The values of `state`:

- `off`: nothing runs.
- `loading`: the server has started and isn't ready yet.
- `running`: the model is ready.
- `failed`: the server ended with an error, or before it was ready. It stays until `/api/stop` or the next start.
- `outside`: a model server runs that Syncyard didn't start. `runtime` and `port` say which, and `model` and `title` are the name it serves, which may not be one of your models and can be `""`. Syncyard never stops it.

`outside` is only reported when Syncyard has nothing of its own to report. A server on a runtime's port is seen whatever it is, and while it is there no model can be started. A server on another port must be run by the same account, is recognised by its program's name (`programs` in the runtime's description, or else the last part of the command's first word), must answer `/v1/models` within about half a second, and never blocks a start.

Syncyard looks at the other ports at most every 2 seconds, and only when `/api/state` is asked. One request does the look and waits for it. A request that comes meanwhile gets the last answer at once, so a server on another port can appear or disappear here a few seconds late.

An example, from the test setup with a stand-in runtime called `fake`:

```json
{
  "state": "running",
  "model": "a",
  "title": "A",
  "version": "First",
  "runtime": "fake",
  "port": 9933,
  "page": "/",
  "since": 1790000000.0,
  "older": false,
  "canRestart": false,
  "log": [],
  "context": 2048,
  "progress": null,
  "frontend": true,
  "gpu": {
    "used": 2048,
    "total": 24576
  },
  "theme": "",
  "notice": null,
  "configError": null,
  "canRestore": true,
  "ratings": {
    "checking": 0,
    "of": 0,
    "checked": 1790000000.0,
    "error": ""
  },
  "revision": 1790000000123
}
```

## `/api/overview`

`GET`. Everything else: folders, runtimes, models and harnesses. The paths of model folders, model files, companions and `others` are given as the setup file writes them: full, or starting with `~/`. So are paths in the runtime descriptions. `harnesses.pi.file` has `~` replaced by the home folder.

| Field | Meaning |
|---|---|
| `configFile` | The setup file, as `--config` gave it, so it can be relative. Without `--config` it is the usual place, as a full path. |
| `modelDirectories` | The listed folders, each with `path`, `error` and `drive`. `error` is `""`, or says why the folder couldn't be read at the last look, or that its drive isn't mounted. `drive` is `null` for a folder on the PC's own disk, or else has `point` (where the drive is mounted, or should be) and `mounted`. |
| `unopened` | How many weight files no runtime opens. |
| `downloading` | How many files were still arriving at the last look. |
| `others` | What no runtime opens, for looking only. See below. |
| `runtimes` | The runtimes by name. See below. |
| `models` | The models. See below. |
| `harnesses` | `pi`. See below. |

Each item of `others` is one folder of weight files that no runtime opens, or one such file that lies among models. It has `folder` (its path), `title`, `size` in bytes, `files` (how many weight files), `root` (the listed folder it is under, as the setup file writes it) and `type`: one of the types below, or `""` when neither its name nor a README beside it says.

Each of `runtimes` is the description from the setup file (`command`, `port`, `opens`, `ready` and `settings`, and `environment`, `page` and others only if the file has them) with three fields added: `program` (the program and what belongs to it, before the first option), `programFound`, and `versionText` (what the program says its version is, or `""`).

Each of `models`:

| Field | Meaning |
|---|---|
| `name` | The name servers report and harnesses use. Other addresses take it as `model`. |
| `title` | The name to show. |
| `file` | The model's file. |
| `companions` | Other files it needs, by kind, such as `mmproj` (the image file). |
| `folder` | The listed folder it is under: the one that holds `file` as written, or else one that holds it through links. A path that goes through a link can lead to a file in another listed folder. |
| `family` | The first folder below `folder` on the way to the file, for grouping models. `""` when the file is directly in `folder`. |
| `size` | In bytes. 0 if it isn't known. |
| `missing` | The file can't be found. |
| `away` | It is missing, and a listed folder it is under couldn't be read at the last look. That is `folder`, or another one that a link in its path leads to. |
| `new` | It has never run. |
| `thinking` | Whether it can think. |
| `type` | What type of model it is: `llm`, `vlm`, `asr`, `clip`, `ocr`, `tts`, `embedding` or `image` (image generation). It is the `type` of the setup file if that has one. Otherwise Syncyard tells from the words in the file's path, then from `pipeline_tag` in the nearest `README.md` beside or above the file (not one in the model folder itself, which is about everything), then from its image file: one that sees makes a `vlm`, one that only hears an `asr`. Anything else is an `llm`. A README that says `llm` gives way to an image file, and an `llm` with a version that has images on is a `vlm`. While the file can't be seen, only its path and its image file count. |
| `context` | The largest context the model was made for, if its file says so, or `null`. |
| `tools` | Whether it can call tools: it is an `llm` or a `vlm`, and its chat template takes them. A file that isn't GGUF has no template to read, and is taken to have one that does. `false` while the file can't be seen. |
| `favorite` | It has a star. All files with one title have it or don't, when set through `/api/favorite`. |
| `runtimes` | The runtimes that open this kind of file. |
| `memory` | What the model held when it last ran, or `null` if Syncyard hasn't measured it yet: `ram` and `vram` in bytes, the `version` and `runtime` it ran with, and `measured`, in seconds since 1970. |
| `current` | The version that last became ready, or `null`. |
| `rating` | `page`, the Hugging Face page the file was downloaded from, such as `owner/name`, and `likes`, how many it had at the last check. `null` if it isn't known. |
| `versions` | Saved versions, oldest first: `name`, `runtime`, `settings`, `extraArguments`, `favorite` and `told`. |
| `harness` | `in` (Pi has it), `linked` (Syncyard looks after it) and `differences`. |

`memory` counts every process of the model's server, so it includes the context and the server's own memory: `ram` and `vram` together are usually more than `size`. Each is the largest seen since that load. It is measured when a model becomes ready, before it is unloaded, and in between when `/api/state` is asked with the GPU. `vram` is `null` without an NVIDIA card.

`told` is what a harness is told about a version: `port`, `context`, `images`, and `guessed`, the names of those values that can't be known for sure. A difference has `field`, `from` (what Pi has) and `to` (what it should be).

A model marked `hidden` in the setup file, or under no listed folder, is left out. Its entry stays in the file. Syncyard hides an entry itself in one case: see [`change`](#apimodel-directorieschange).

`harnesses.pi` has `file` (Pi's `models.json`), `error` (why it can't be read, or `null`), `lostDefault` (a warning that Pi's default model is gone, or `""`) and `entries`. There is one entry for each model Pi has on this PC, and one for each linked model it lacks:

| Field | Meaning |
|---|---|
| `name` | The model's name in Pi. |
| `provider` | Pi's provider. `""` when it isn't in Pi. |
| `model` | The Syncyard model this entry stands for, or `null`. |
| `runtime` | The runtime on its port, or `port <number>`. |
| `context` | What Pi has. 0 when it isn't in Pi. |
| `state` | `matches`, `out of date`, `not synced` (Pi has it, Syncyard doesn't look after it), `not in Pi yet`, `another copy` or `no model file`. |
| `differences` | As above. |
| `note` | Something worth knowing, or `""`. |
| `isDefault` | It is Pi's default model. |

An example, from the test setup. It has one extra weight file, in `/models/extras`, and two of the stand-in runtime's settings are left out:

```json
{
  "configFile": "/example/config/syncyard.json",
  "modelDirectories": [
    {
      "path": "/models",
      "error": "",
      "drive": null
    }
  ],
  "unopened": 1,
  "downloading": 0,
  "runtimes": {
    "fake": {
      "command": [
        "python3",
        "/opt/fake_server.py",
        "--file",
        "{file}",
        "--name",
        "{name}",
        "--port",
        "{port}"
      ],
      "programs": ["fake_server.py"],
      "environment": {},
      "port": 9933,
      "opens": ["*.fake"],
      "ready": "/health",
      "page": "/",
      "settings": {
        "context": {
          "label": "Context",
          "group": "loading",
          "type": "number",
          "min": 512,
          "max": 1048576,
          "arguments": [
            "--context",
            "{value}"
          ],
          "whole": true,
          "default": 2048
        },
        "images": {
          "label": "Images",
          "group": "loading",
          "type": "choice",
          "default": "off",
          "choices": {
            "off": [],
            "on": [
              "--file",
              "{mmproj}"
            ]
          }
        }
      },
      "program": "python3 /opt/fake_server.py",
      "programFound": true,
      "versionText": ""
    }
  },
  "models": [
    {
      "name": "a",
      "title": "A",
      "file": "/models/a.fake",
      "missing": false,
      "folder": "/models",
      "away": false,
      "family": "",
      "favorite": false,
      "rating": null,
      "size": 0,
      "memory": null,
      "new": false,
      "thinking": false,
      "type": "llm",
      "context": null,
      "tools": true,
      "companions": {},
      "runtimes": ["fake"],
      "current": "First",
      "versions": [
        {
          "extraArguments": [],
          "favorite": false,
          "name": "First",
          "runtime": "fake",
          "settings": {
            "context": 2048
          },
          "told": {
            "port": 9933,
            "context": 2048,
            "images": false,
            "guessed": []
          }
        }
      ],
      "harness": {
        "in": true,
        "linked": true,
        "differences": []
      }
    },
    {
      "name": "b",
      "title": "B",
      "file": "/models/b.fake",
      "missing": false,
      "folder": "/models",
      "away": false,
      "family": "",
      "favorite": false,
      "rating": null,
      "size": 0,
      "memory": null,
      "new": true,
      "thinking": false,
      "type": "llm",
      "context": null,
      "tools": true,
      "companions": {},
      "runtimes": ["fake"],
      "current": null,
      "versions": [
        {
          "extraArguments": [],
          "favorite": false,
          "name": "First",
          "runtime": "fake",
          "settings": {
            "context": 2048
          },
          "told": {
            "port": 9933,
            "context": 2048,
            "images": false,
            "guessed": []
          }
        }
      ],
      "harness": {
        "in": false,
        "linked": false,
        "differences": []
      }
    }
  ],
  "others": [
    {
      "folder": "/models/extras",
      "title": "extras",
      "size": 1024,
      "files": 1,
      "type": "",
      "root": "/models"
    }
  ],
  "harnesses": {
    "pi": {
      "file": "/example/pi/models.json",
      "error": null,
      "lostDefault": "",
      "entries": [
        {
          "name": "a",
          "provider": "syncyard-fake",
          "model": "a",
          "runtime": "fake",
          "context": 2048,
          "state": "matches",
          "differences": [],
          "note": "",
          "isDefault": false
        }
      ]
    }
  }
}
```

## `/api/start`

`POST`. Start a saved version. A model that is running is stopped first.

| Field | Type | |
|---|---|---|
| `model` | text | The model's name. |
| `version` | text | The version's name. |

Answers `{}` as soon as the server has started, not when the model is ready: follow `/api/state`. When it becomes ready, it becomes the model's `current` version, and Pi is updated if the model is linked.

Refused while another model is loading; when the file is missing, or a listed folder it is under isn't connected, also one that a link in its path leads to (the error names that folder); when the program isn't found; when the settings don't make a command; and when a server Syncyard didn't start is on a runtime's port.

## `/api/stop`

`POST`, no fields. Stop the model Syncyard started, or clear a `failed` one. It never stops another server.

## `/api/rescan`

`POST`, no fields. Look at the model folders again. New models get an entry in the setup file, and known ones an image file that arrived later.

It also looks at whether each folder's drive is mounted. A drive that isn't is known from `/etc/fstab`, or from a path like `/run/media/you/drive`. Then an empty folder counts as one that can't be read, so its models are `away` and not just missing. Syncyard never mounts a drive itself.

While a listed folder can't be read, Syncyard can't tell where links through it lead. So a new file gets no entry yet if it has the same file name as a model that is `away`. The first look after the folder is back settles it.

## `/api/preview`

`POST`. The command that settings would give. Nothing is saved or started.

| Field | Type | |
|---|---|---|
| `model` | text | The model's name. |
| `runtime` | text | The runtime's name. |
| `settings` | object | Values by setting. |
| `extra` | text | More arguments, written as on a command line. |

Answers `{"command": [...], "errors": {...}}`. `command` is one argument per item. `errors` says what is wrong, by setting, with `extraArguments` for `extra`; what is wrong is left out of the command.

## `/api/versions`

`POST`. Save settings as a new version.

| Field | Type | |
|---|---|---|
| `model` | text | The model's name. |
| `name` | text | The new version's name. `""` gives it a name such as `Version 2`. |
| `runtime` | text | The runtime's name. |
| `settings` | object | Values by setting. An empty value is left out. |
| `extra` | text | More arguments, written as on a command line. |

Answers `{"name": "..."}`, the name it got. A version is never replaced: a name the model already has is refused.

## `/api/versions/update`

`POST`. Change a saved version in place. It keeps its name, its star and its place in the list.

| Field | Type | |
|---|---|---|
| `model` | text | The model's name. |
| `name` | text | The version's name. |
| `runtime` | text | The version's runtime. Another one is refused. |
| `settings` | object | Values by setting. They replace all earlier ones. An empty value is left out. |
| `extra` | text | More arguments, written as on a command line. |

A server that runs with this version goes on as it is, and the state says `older`.

## `/api/versions/delete`

`POST`. Delete a saved version.

| Field | Type | |
|---|---|---|
| `model` | text | The model's name. |
| `name` | text | The version's name. |

Refused for the only version of a model, and for one that is loading or running. If it was the model's `current` version, the newest one left takes its place. Pi's file isn't changed.

## `/api/versions/rename`

`POST`.

| Field | Type | |
|---|---|---|
| `model` | text | The model's name. |
| `old` | text | The version's name now. |
| `new` | text | Its new name. |

## `/api/favorite`

`POST`. Give a model or one of its versions a star, or take it away. It changes nothing that runs, and Pi isn't told.

| Field | Type | |
|---|---|---|
| `model` | text | The model's name. |
| `version` | text | The version's name. `""` means the model, with every other file shown under the same title. |
| `favorite` | `true` or `false` | |

## `/api/harness/put`

`POST`. Add a model to Pi, or bring it up to date, and keep it that way from then on. Pi is told about the model's `current` version, or the newest if it has none.

| Field | Type | |
|---|---|---|
| `model` | text | The model's name. |

Refused while the model runs on older settings (`older` in the state), because Pi would be told what its server doesn't have. Starting it again brings a linked model up to date by itself.

## `/api/harness/remove`

`POST`.

| Field | Type | |
|---|---|---|
| `name` | text | The entry's `name`. |
| `provider` | text | The entry's `provider`. |

With a provider, that entry is removed from Pi, which is backed up first. If it is the entry that counts for a linked model, Syncyard also stops looking after the model. Removing `another copy` leaves the model linked.

With `""`, Pi's file isn't touched. For an entry that is `not in Pi yet`, Syncyard stops looking after the model; while Pi has the model, nothing changes.

## `/api/harness/update-all`

`POST`, no fields. Bring every linked model in Pi up to date, and add those it lacks. A model that runs on older settings is left out, until it is started again.

## `/api/runtimes`

`POST`. Change a runtime's program and port.

| Field | Type | |
|---|---|---|
| `name` | text | The runtime's name. |
| `program` | text | The program and what belongs to it, without options. |
| `port` | whole number | 1024 to 65535, not 9930, and no other runtime's. |

This doesn't change the runtime's `programs` list. Pi learns a new port when the model is next started or updated.

## `/api/runtimes/add`

`POST`. Describe another runtime. It starts with no settings.

| Field | Type | |
|---|---|---|
| `name` | text | A new name. |
| `command` | text | The command, written as on a command line, with `{file}` or `{folder}`, and `{name}` and `{port}` where they belong. |
| `port` | whole number | As above. |
| `opens` | text | File patterns such as `*.gguf`, separated by spaces or commas. |
| `ready` | text | The address that answers 200 once the model is loaded. `""` means `/health`. |

## `/api/model-directories/add`

`POST`. List another model folder.

| Field | Type | |
|---|---|---|
| `path` | text | A full path, or one starting with `~/`, to a folder that exists and isn't listed. |

## `/api/model-directories/change`

`POST`. Say where a folder is now, after you moved it. Every model file and companion file under `old` gets the new start in its path. If `old` is a listed folder, `new` takes its place in the list, or `old` is just dropped if `new` is already listed. If `old` is below a listed folder, the list stays as it is, so models moved outside every listed folder leave the overview. No file is touched.

| Field | Type | |
|---|---|---|
| `old` | text | A listed folder, or one below it. |
| `new` | text | Where it is now: a full path, or one starting with `~/`, to a folder that exists. |

Refused if a model's file is still in the old place and not in the new one, so move the folder first.

A look at the folders after the move may already have given a moved file a new entry. If that entry is untouched and the file is gone from the old place, the model that moves takes the file over, and the new entry is marked `hidden` in the setup file. Untouched means that it has only the one version a new model gets, `Starting settings`, never became ready, has no star, and is linked to no harness.

Any other new path that already belongs to another model is refused. If the moving model's own file is still in the old place too, move that file somewhere else first. If the other model has been used or set up, remove one of the two entries from the setup file first, by hand.

## `/api/model-directories/remove`

`POST`. Stop looking in a folder. Its models leave the overview, unless another listed folder holds them. Their entries, versions and harness links stay.

| Field | Type | |
|---|---|---|
| `path` | text | A listed folder. |

## `/api/ratings/refresh`

`POST`, no fields. Ask Hugging Face how many likes the models' pages have, and keep the answers. It answers `{}` at once: follow `ratings` in `/api/state`, then read `rating` in `/api/overview`. Refused while a check is going on.

**This is the only address that makes Syncyard go online**, and it does so only when asked. It uses no account, and sends `https://huggingface.co` the names of model files and folders, to search for, and the revisions they were downloaded at.

A model is looked up only if it was downloaded with Hugging Face's own tools, which leave the revision in a `.cache/huggingface` folder beside the file. The page that has both the file and that revision is the right one. Later checks go straight to that page, also while the model's folder isn't connected.

If Hugging Face can't be reached or refuses, the check stops, `error` says why, and every rating it didn't get to stays as it was. When a page is gone and the model isn't found on another one, its rating goes too, but not while the model's folder isn't connected. Ratings are kept in `ratings.json` in the folder given with `--state`, not in the setup file.

## `/api/config/restore`

`POST`, no fields. Replace the setup file with the last one that worked. A copy of the replaced file is kept in the backups.
