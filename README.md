<picture><img src="src/syncyard/web/logo.svg" alt="Syncyard" width="320"></picture>

Syncyard connects the models on your disk, the runtimes that run them, and the harnesses that use them. Set a model up once, and all three stay in agreement.

![The Models page: every model as a card, with its size on disk and the RAM and VRAM it held, and the running model in the bar at the bottom](docs/screenshot.png)

## Why

Some tools run models, and others edit harness settings. With one of each, details such as the context size get typed by hand in two or three places, and drift apart.

With Syncyard you:

1. Download a model into one of your model folders. Syncyard finds it and matches it to a runtime that can open it.
2. Open its card, pick settings, save them under a name, and press Load.
3. Add it to your harness once. From then on, every Load keeps the harness right: address, context size and image support.

Nothing loads until you press Load.

## How it works

![Syncyard finds models, starts runtime servers and updates harnesses. Harnesses talk to the runtime servers directly.](docs/diagram.svg)

Syncyard is a small Python service with a plain web page, and no dependencies. A running model is its own systemd unit, so closing Syncyard interrupts nothing.

Your models can be in several folders, also on different drives; subfolders are fine. Syncyard never moves, renames or deletes anything there. When a drive isn't connected, its models keep their settings and versions, and can be loaded again once it is back.

A model server that you started yourself is noticed: Syncyard shows it, and never stops it. While one is on a runtime's port, Syncyard loads no model.

## The Models page

Every model is a card. Click one to see its settings and saved versions, and to load or unload it. Loading a model unloads the one that runs.

- Sort the cards by name, size or rating, and group them by family: the first folder below your model folder.
- **Filters** opens the rows that narrow the cards: by type, runtime, what a model can do (images, thinking, tools), size, context, status, folder, and whether it is in Pi. Choices in one row widen each other, except in **Can do**, where a model must do all of them; the rows narrow each other. Each choice says how many cards it would show, and what you have pressed is listed above the cards, where it can be removed.
- A model's type is one of LLM, VLM, ASR, CLIP, OCR, TTS, Embedding and Image generation. Syncyard reads it from the file's name and folders, then from the README downloaded with it, then from the file that lets it see or hear. If it gets one wrong, set `type` in the setup file.
- Open a model and press the star beside its name, or beside one of its versions, to keep it among your favorites.
- A card has a part for each runtime that opens the model, with its size on disk and, once you have loaded it there, the RAM and the VRAM it held when it last ran. Those include the context and the server's own memory, so together they can be more than the size on disk.
- **Save** changes the open version, and **Save as new** adds one. A version can be renamed, and deleted unless it is the only one or in use.
- While a model loads, the bar at the bottom says how much of it has loaded.
- The rating is the number of likes of the Hugging Face page a model was downloaded from. It is known only for models downloaded with Hugging Face's own tools, and changes only when you press **Refresh ratings**.
- The button that says how many models and folders there are opens the list of folders. It says which are on another drive and whether that is mounted, and **Refresh** reads them all again at once. Otherwise the page does that every 30 seconds.

## Install

You need Linux with systemd 254 or newer, [uv](https://docs.astral.sh/uv/), and at least one runtime.

```sh
uv tool install git+https://github.com/mamounalghaslan/syncyard
syncyard install
```

Then open <http://127.0.0.1:9930>. The first time, it asks where your models are. You can add, change and remove folders later on the Models page. Removing one only takes its cards off the page: nothing on the disk is touched, and the settings are back when you add it again.

`syncyard install` makes a service that starts when you log in; `syncyard uninstall` removes it. To try it without a service, run `syncyard`.

To update: `uv tool upgrade syncyard && syncyard install`.

If you only want the backend, for a page or widget of your own, use `syncyard install --no-page`, or `syncyard --no-page` without a service. See [the API](docs/api.md).

## The setup file

Everything Syncyard knows is in `~/.config/syncyard/syncyard.json`: model folders, runtimes, models with their saved versions, and harnesses. The page edits this file, and so can you, a script or an agent.

- A change is picked up within about two seconds and checked first. If it has a mistake, Syncyard keeps using the last good one and tells you what is wrong.
- `modelDirectories` is a list of full paths, and every model's `file` and `companions` are full paths too. A path can start with `~/`. If you move a folder, press **Change** beside it in the list of folders, or use the [`change` address of the API](docs/api.md#apimodel-directorieschange). Both rewrite the paths of its models.
- `"favorite": true` on a model or a version gives it a star.
- `"type"` on a model says what it is when Syncyard reads it wrong: `llm`, `vlm`, `asr`, `clip`, `ocr`, `tts`, `embedding` or `image`. Syncyard never writes it.
- A file from version 0.1, with one model directory, is upgraded when it is first read. A copy of the old one is kept with the others.
- Editing the file never starts or stops a model, and never changes a harness. The page shows what is out of date, and you decide when to apply it.
- The last 20 copies are kept in `~/.local/state/syncyard/`.

To let an agent manage your models, point it at the file and at [its schema](src/syncyard/syncyard.schema.json).

## Runtimes

These descriptions are included:

| Runtime | For | Starts | Opens | Tested with |
|---|---|---|---|---|
| [llama.cpp](https://github.com/ggml-org/llama.cpp) | chat, images, speech to text, OCR | `llama-server` | `*.gguf` | many models |
| Basalt | chat | `basalt-inference serve` | `*.basalt` | Qwen4 |
| [qwentts.cpp](https://github.com/ServeurpersoCom/qwentts.cpp) | text to speech | `tts-server` | `qwen-talker-*.gguf` | Qwen3-TTS |
| [whisper.cpp](https://github.com/ggml-org/whisper.cpp) | speech to text | `whisper-server` | `ggml-*.bin` | Whisper large-v3-turbo, English and Arabic |
| llama.cpp embeddings | embeddings | `llama-server --embeddings` | `embeddinggemma-*.gguf`, `*-embedding-*.gguf`, `bge-*.gguf` | EmbeddingGemma 2 |
| [CrispEmbed](https://github.com/CrispStrobe/CrispEmbed) | CLIP | `crispembed-server` | `clip-vit-*.gguf` | [CLIP ViT-B/16](https://huggingface.co/cstr/clip-vit-base-patch16-GGUF) |
| [stable-diffusion.cpp](https://github.com/leejet/stable-diffusion.cpp) | image generation, a model in parts | `sd-server --diffusion-model` | `krea2_*.safetensors`, `qwen_image_*_int8*.safetensors` | Krea 2 Turbo FP8, Qwen-Image 2.1 INT8 |
| stable-diffusion.cpp checkpoint | image generation, a model in one file | `sd-server -m` | `flux1-*-fp8.safetensors`, `sd_xl_*.safetensors` | FLUX.1 schnell FP8 |

Nothing else has been tested: no SDXL file, and not the NVFP4 file of Krea 2, which stable-diffusion.cpp could not read. If your programs have other names, change **Program** on the Runtimes page. The names Syncyard looks for on other ports are the `programs` list in the runtime's description in the setup file, which that change does not update.

- **qwentts.cpp** runs Qwen3-TTS. Keep its `qwen-talker-*.gguf` models and the `qwen-tokenizer-12hz-*.gguf` file in one folder. The server answers on `/v1/audio/speech`.
- **whisper.cpp** answers on `/v1/audio/transcriptions`. The language is a setting of the model, as is translating to English.
- **llama.cpp embeddings** answers on `/v1/embeddings`. A file it opens is left to it alone, so llama.cpp doesn't offer to chat with it.
- **CrispEmbed** takes the image half of a CLIP model as the model, and looks for the text half, `clip-text-base-q8_0.gguf`, in the same folder. It reads only its own GGUF files, so not SigLIP or other CLIP models as they are downloaded.
- **stable-diffusion.cpp** needs the text encoder and the VAE that belong to a model in parts. Choose them under **Text encoder and VAE** on the model's card before loading it: the choices expect the folders `text_encoders` and `vae` beside the model's `diffusion_models` folder, with the file names of the Krea 2 and Qwen-Image 2.1 downloads for ComfyUI. A model in parts can make no picture without them.
- Both image runtimes have **Steps** and **Guidance (CFG)**. The server starts with 20 steps and a guidance of 7, which is far too much for a turbo or schnell model: FLUX.1 schnell wants 4 steps and a guidance of 1, Krea 2 Turbo 8 steps and 1. Pictures are asked for on `/v1/images/generations`.

A new setup gets all of them. To add one to an older setup, copy its description from [the included ones](src/syncyard/runtimes) to `runtimes` in the setup file, under the file's name without `.json`.

Any other runtime can be described without changing code, if it starts with one command, loads one model, stays in the foreground and offers an OpenAI-style API. Press **Add runtime**, or add it to the file under `runtimes`:

```json
"my-server": {
  "command": ["my-server", "--model", "{file}", "--name", "{name}", "--port", "{port}"],
  "environment": {},
  "port": 9934,
  "opens": ["*.gguf"],
  "ready": "/health",
  "page": "/",
  "settings": {
    "context": {
      "label": "Context", "group": "loading", "type": "number",
      "min": 512, "max": 1048576, "whole": true, "default": 32768,
      "arguments": ["--context", "{value}"]
    },
    "images": {
      "label": "Images", "group": "loading", "type": "choice", "default": "off",
      "choices": { "off": [], "on": ["--projector", "{mmproj}"] }
    },
    "temperature": {
      "label": "Temperature", "group": "answers", "type": "number", "min": 0, "max": 2,
      "arguments": ["--temperature", "{value}"]
    }
  }
}
```

- `command` can use `{file}`, `{folder}` (the file's folder), `{name}` and `{port}`.
- `opens` lists file names. A pattern that says more than the ending, such as `"voice-*.gguf"`, keeps those files from runtimes that list only `*.gguf`. It also lets in GGUF files without a chat template, such as speech models, which are otherwise left out.
- A command with `{folder}` and no `{file}` opens the whole folder as one model.
- `ready` must answer 200 only once the model is loaded.
- `progress` is optional: a regular expression with two groups that finds in the server's log how much is loaded and how much there is, such as `"loaded ([\\d.]+)/([\\d.]+) GiB"`. Without it, Syncyard goes by how much of the model's file was read, leaving out the large tables that llama.cpp reads only when it needs them.
- Each setting becomes a field on the Models page. Left empty, it adds nothing to the command.
- `context` and `images` have a fixed meaning, because harnesses need to know them.

Ollama and LM Studio don't fit: they keep their own model library and load models on request.

## Harnesses

Version 1 works with [Pi](https://pi.dev). Syncyard adds, updates and removes local models in Pi's `models.json`, and leaves everything else in it alone. The file is backed up before each change. A model that you remove and add again gets its Pi settings back, and a model that is new to Pi gets the thinking levels that its GGUF file or its running server lists. Syncyard keeps the address, the context and image input in step with the model's settings. Anything else you set in Pi by hand, such as thinking levels and temperatures, is never replaced.

If the file has `//` comments, Syncyard reads it but doesn't change it, because the comments would be lost.

Each harness is one small piece of code, like [pi.py](src/syncyard/pi.py).

## Limits

- Linux with systemd 254 (2023) or newer only.
- One model runs at a time.
- Syncyard goes online for one thing only: when you press Refresh ratings, it asks Hugging Face for the likes of the pages your models came from. It sends their names and revisions, and no account.
- It can be reached from this PC only, and so can the servers it starts with the included descriptions.
- Only the account that runs Syncyard can use its page. The model servers have no such check, so other accounts on the same PC can send requests to a running model.
- GPU memory, also that of a model, is shown for NVIDIA cards only.

## Develop

```sh
uv run pytest
```

The page tests need Chrome, and are skipped without it. They use temporary folders and a fake runtime, never your own setup.

Build on it, fork it, or make it your own: you're more than welcome.

Made by [Mamoun Alghaslan](https://github.com/mamounalghaslan) with [Claude](https://claude.com/claude-code).

[MIT](LICENSE)
