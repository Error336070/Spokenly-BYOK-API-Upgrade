<p align="center">
  <img src="docs/assets/banner.svg" alt="Spokenly BYOK API Upgrade. A recorded command, Open the OpenRouter dashboard, is aligned word by word under its waveform, and the transcript arrives 200 ms after the key is released." width="100%">
</p>

<p align="center">
  <a href="https://www.python.org/"><img src="https://img.shields.io/badge/Python-3.12+-5A4E40?style=flat-square&labelColor=211C18&logo=python&logoColor=white" alt="Python 3.10+"></a>
  <a href="https://fastapi.tiangolo.com/"><img src="https://img.shields.io/badge/FastAPI-local_proxy-5A4E40?style=flat-square&labelColor=211C18&logo=fastapi&logoColor=white" alt="FastAPI"></a>
  <a href="#run-it-in-the-background"><img src="https://img.shields.io/badge/Windows-10_and_11-5A4E40?style=flat-square&labelColor=211C18&logo=windows11&logoColor=white" alt="Windows 10 and 11"></a>
  <a href="#connect-spokenly"><img src="https://img.shields.io/badge/API-OpenAI_compatible-5A4E40?style=flat-square&labelColor=211C18&logo=openai&logoColor=white" alt="OpenAI-compatible API"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-F2B544?style=flat-square&labelColor=211C18" alt="MIT license"></a>
</p>

<p align="center">
  <a href="#quick-start">Quick start</a>&emsp;&emsp;<a href="#how-it-works">How it works</a>&emsp;&emsp;<a href="#benchmarks">Benchmarks</a>&emsp;&emsp;<a href="#configuration">Configuration</a>&emsp;&emsp;<a href="#tools">Tools</a>&emsp;&emsp;<a href="#faq">FAQ</a>
</p>

<br>

[Spokenly](https://spokenly.app) accepts any OpenAI-compatible transcription endpoint, but it only sends a model name, an API key and a language. You can't turn on a provider's filler-free mode, pass a word list, pick a region or change how the audio is uploaded.

This proxy runs on `127.0.0.1` between Spokenly and the speech-to-text providers. Spokenly talks to it as if it were OpenAI. For each request the proxy picks a provider, adds that provider's options and your vocabulary, re-encodes the audio, and returns the transcript in OpenAI's format.

On my own dictation, short commands come back in about 200 ms. Before the upload changes and the switch to AssemblyAI's own API, they took 640 ms.

<table>
<tr>
<td width="50%" valign="top">

**Filler-free transcripts.** MAI-Transcribe 2 gets `transcribeStyle: clean`, which drops "um", "uh" and repeated words.

**One vocabulary file.** The proxy sends your word list in each provider's own format: phrase lists, key terms or a prompt. It trims the list to each provider's limit.

**Smaller uploads.** WAV becomes lossless FLAC at about 45% of the size, sent as a raw file instead of base64.

</td>
<td width="50%" valign="top">

**Switchable backends.** Each route runs through OpenRouter or the provider's own API. Changing one line in `config.yaml` switches it, and Spokenly keeps working.

**A request log.** Every dictation records its latency, cost, provider and transcript in SQLite. A shootout tool scores models on your recordings.

**Background operation.** It starts at login, reloads its config while running, keeps connections open between dictations and shows a Windows notification when a provider fails.

</td>
</tr>
</table>

## Quick start

You need Windows 10 or 11, Python 3.12 or newer, Spokenly, and an API key from [OpenRouter](https://openrouter.ai) or [AssemblyAI](https://www.assemblyai.com).

```powershell
git clone https://github.com/Error336070/Spokenly-BYOK-API-Upgrade.git
cd Spokenly-BYOK-API-Upgrade

python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt -c constraints.txt

copy .env.example .env                       # then add your API key
copy vocabulary.example.txt vocabulary.txt   # then add the words models get wrong

.\.venv\Scripts\python.exe -m proxy
```

Open <http://127.0.0.1:8765/health> to check that it's running.

### Connect Spokenly

Add a custom OpenAI-compatible transcription provider in Spokenly with these values.

| Field | Value |
|---|---|
| Base URL | `http://127.0.0.1:8765/v1` |
| API key | anything, for example `local` |
| Model | `mai-clean`, `assembly` or `gpt` |
| Language | `en` |

> [!TIP]
> Add one Spokenly provider per route, so you can switch models from Spokenly's menu. If you set `PROXY_API_KEY` in `.env`, use that value as the API key.

## How it works

<p align="center">
  <img src="docs/assets/pipeline.svg" alt="Spokenly sends WAV audio to the proxy, which routes it, re-encodes it to FLAC, adds provider options and vocabulary, and sends it to OpenRouter or a native API. Every request is logged to SQLite." width="100%">
</p>

1. Spokenly uploads the recording with a model name, and the proxy treats that name as a route.
2. The route in `config.yaml` names the backend and the provider options.
3. The proxy re-encodes WAV to FLAC in about 10 ms and uploads it as a raw file.
4. The transcript goes back to Spokenly in the format it asked for. The proxy supports `json`, `text`, `verbose_json`, `srt` and `vtt`.
5. The proxy sends the transcript first and then logs the request in a worker thread, so a slow or failed log write does not affect Spokenly. For OpenRouter requests it also fetches OpenRouter's own latency figure in the background, so you can separate model time from network time.

The request log's `processing_ms` column measures processing before the SQLite write. `stats.py` labels it `pre-log`. Logs from older versions called it `total_latency_ms`; the proxy renames it on startup. Successful transcriptions and handled provider errors also return `Server-Timing`, where `handler` measures the time up to response construction. It includes neither delivery to Spokenly nor the log write, whose duration is in `proxy.log`. For `verbose_json`, language comes from the provider when available, otherwise the single language sent upstream, including native route overrides. An unknown language or multiple candidate languages stay `null`.

## Benchmarks

I measured everything on my own push-to-talk dictation against EU endpoints in October 2026. Your numbers will depend on your location and connection.

<p align="center">
  <img src="docs/assets/speed.svg" alt="AssemblyAI latency. Short commands went from 640 to 200 ms, a 12 second dictation from 969 to 551 ms, and a 55 second paragraph from 3254 to 1371 ms." width="100%">
</p>

The FLAC upload saved the most time on long recordings, because there is less data to send. Switching to AssemblyAI's own API saved the most on short commands, because it removes OpenRouter's extra hop. Transcripts were identical in every configuration.

<p align="center">
  <img src="docs/assets/shootout.svg" alt="Scatter chart of word error rate against latency for seven models. AssemblyAI, MAI-Transcribe 2 and GPT Transcribe are the most accurate, under 1.1 seconds." width="100%">
</p>

<details>
<summary><b>Exact numbers</b></summary>
<br>

All seven models ran through OpenRouter on the same 7 recordings, before the upload changes.

| Model | Word error rate | Fillers kept | Vocabulary missed | Median latency | Cost per clip |
|---|---:|---:|---:|---:|---:|
| AssemblyAI Universal-3.6 Pro | 1.9% | 1 | 0 | 638 ms | $0.00100 |
| MAI-Transcribe 2, clean style | 2.5% | 0 | 1 | 1042 ms | $0.00035 |
| GPT Transcribe | 3.2% | 0 | 0 | 964 ms | $0.00093 |
| Voxtral Mini Transcribe 3 | 5.1% | 5 | 0 | 630 ms | $0.00067 |
| Voxtral Small Transcribe 3 | 5.7% | 3 | 0 | 1095 ms | $0.00076 |
| ElevenLabs Scribe v2 | 5.7% | 0 | 5 | 1017 ms | $0.00073 |
| Gemini 3.5 Transcribe | 12.1% | 4 | 5 | 2897 ms | $0.00104 |

AssemblyAI latency, median of 3 runs:

| Recording | Before | FLAC upload | AssemblyAI API with FLAC | Speed-up |
|---|---:|---:|---:|---:|
| Short command, 2 to 4 s | 640 ms | 340 ms | 200 ms | 3.2x |
| Dictation, 12 s | 969 ms | 636 ms | 551 ms | 1.8x |
| Paragraph, 55 s | 3254 ms | 1631 ms | 1371 ms | 2.4x |

</details>

## Routes

The model name Spokenly sends selects a route. An unknown name uses `default_route`.

| Route | Through OpenRouter | Through the provider's API | Options sent |
|---|---|---|---|
| `mai-clean` | `microsoft/mai-transcribe-2` | Azure Speech fast transcription | clean style and a phrase list |
| `assembly` | `assemblyai/universal-3-6-pro` | AssemblyAI Sync API in the EU, Universal-3.5 Pro | key terms |
| `gpt` | `openai/gpt-transcribe` | not available | vocabulary as a prompt |

To move a route to the provider's own API, change its backend. The proxy picks up the change within a second.

```yaml
  assembly:
    backend: native     # or openrouter
```

<details>
<summary><b>Which provider options OpenRouter passes on</b></summary>
<br>

OpenRouter drops option keys it doesn't recognize without an error. I checked each option by sending the same clip with and without it. [`scripts/probe_options.py`](scripts/probe_options.py) repeats the test.

| Model | Option | Result |
|---|---|---|
| MAI-Transcribe 2 | `azure.enhancedMode.modelOptions.transcribeStyle: clean` | removes fillers and repeated words |
| MAI-Transcribe 2 | `azure.phraseList.phrases` | fixes rare words |
| AssemblyAI | `assemblyai.keyterms_prompt` | fixes rare words |
| AssemblyAI | `disfluencies: false`, or a prompt asking for no fillers | no effect |
| GPT Transcribe | `openai.prompt` listing the vocabulary | fixes rare words |
| Voxtral | `mistral.context_bias` as a comma-separated string | fixes rare words. A JSON list is ignored. |
| ElevenLabs Scribe v2 | `no_verbatim` | removes repeated words but keeps "um" and "uh" |
| ElevenLabs Scribe v2 | `keyterms` in any form | ignored |
| Gemini 3.5 Transcribe | `prompt` | HTTP 400 |
| every model | top-level `keyterms` | HTTP 400 |

</details>

## Configuration

The proxy reads three files. It reloads `config.yaml` and `vocabulary.txt` within a second of a save. Before it accepts an edit, it checks every value's type and range and builds a test request for each route. If an edit is invalid, it keeps the previous version and shows a notification with the error. A dictation already in progress finishes with the settings it started with.

These settings only change after a restart: `server.host`, `server.port`, `logging.db_path`, and `base_url`, `app_title` and `app_referer` under `openrouter`.

| File | In git | Contents |
|---|:---:|---|
| `config.yaml` | yes | routes, backends, timeouts, upload, logging and notification settings |
| `vocabulary.txt` | no | your own terms, one per line |
| `.env` | no | API keys, read only at startup |

<details>
<summary><b>config.yaml settings</b></summary>
<br>

| Key | Default | Effect |
|---|---|---|
| `default_route` | `mai-clean` | route for unknown model names |
| `language` | `en` | used when Spokenly sends no language |
| `timeouts.request_s` | `15` | shortest time limit for a provider request, in seconds |
| `timeouts.base_s` | `10` | longer clips get `base_s` plus `per_audio_second_s` for each second of audio |
| `timeouts.per_audio_second_s` | `0.15` | with the defaults, a 3 minute clip gets 37 s |
| `upload.flac` | `true` | re-encode WAV to FLAC before sending |
| `openrouter.multipart` | `true` | upload a raw file instead of base64 JSON |
| `keep_warm.enabled` | `true` | ping providers every `keep_warm.interval_s` seconds (60) for 30 minutes after your last dictation. The pings are free. On AssemblyAI they also replace a connection that has become slow or is about to close. |
| `logging.save_audio` | `false` | keep recordings in `data/clips` |
| `logging.retention_days` | `7` | age at which recordings, log rows and log files are deleted. `0` keeps them. |
| `logging.failed_clips_dir` | `data/failed` | where the proxy keeps audio from failed requests |
| `notifications.consecutive_errors` | `3` | failures in a row before a notification |
| `routes.<name>.backend` | `openrouter` | `openrouter` or `native` |
| `credit.enabled` | `true` | check the OpenRouter key's remaining credit at startup and every `credit.interval_s` seconds (4 hours) |
| `credit.low_usd` | `1` | notify when the OpenRouter key, or the AssemblyAI estimate, has less than this many dollars left |
| `credit.assemblyai_hourly_rate_usd` | `null` | your AssemblyAI price per audio hour, for the estimate in `stats.py` |
| `credit.assemblyai_starting_credit_usd` | `null` | your AssemblyAI credit at the start, for the same estimate |

Each route has an `openrouter:` block and can have a `native:` block. They hold the model, any extra request fields, and how to send the vocabulary (`vocab_path`, `vocab_max`, `vocab_join`, `vocab_template`).

The credit check reads the key's spending limit from OpenRouter's [GET /key](https://openrouter.ai/docs/api/api-reference/api-keys/get-current-api-key), which costs nothing. It only works if the key has a limit set. AssemblyAI has no balance endpoint, so the proxy estimates the credit used from the audio minutes of successful native AssemblyAI requests and the configured hourly rate. Before retention deletes old log rows, it adds their counts and audio seconds to a `usage_rollup` table in the same transaction, so the estimate keeps covering them. That table holds no transcripts or audio. A database from an older version starts its totals at the oldest row still present. Usage deleted before that, use outside the proxy and failed requests are not counted. When a route uses AssemblyAI natively, the credit check also notifies you when the estimate falls below `credit.low_usd`.

For a closer estimate, read the balance on the AssemblyAI dashboard and run `stats.py --calibrate-balance 12.34` with that number. The proxy then subtracts only the audio sent after that moment. The balance is stored in the local request log, not in `config.yaml`. `stats.py --clear-calibration` goes back to `assemblyai_starting_credit_usd`.

Spokenly sends 16-bit WAV, which the proxy re-encodes to FLAC without loss. A 24-bit WAV also stays lossless. A floating-point WAV is converted to 24-bit FLAC.

</details>

<details>
<summary><b>.env variables</b></summary>
<br>

| Variable | Needed for |
|---|---|
| `OPENROUTER_API_KEY` | routes on `backend: openrouter` |
| `ASSEMBLYAI_API_KEY` | `assembly` on `backend: native` |
| `AZURE_SPEECH_KEY` and `AZURE_SPEECH_REGION` | `mai-clean` on `backend: native`. MAI-Transcribe runs in `northeurope`. |
| `PROXY_API_KEY` | optional. When set, Spokenly must send this key. |

</details>

## Tools

Run each one with `.\.venv\Scripts\python.exe scripts\<name>.py`.

| Command | Result |
|---|---|
| `stats.py` | latency, errors and cost per backend, audio minutes, AssemblyAI request times and request ids, and how often a request opened a new connection after each length of pause. `--since` limits these to a period. The AssemblyAI credit estimate always covers all tracked requests. |
| `retry.py [clip]` | sends the newest pending failed clip, or the one you name, through the proxy on its original route and prints the text. `--copy` also puts it on the clipboard. `--list` shows the pending clips. A nonempty transcript marks the clip recovered in its `.json` file, and the audio stays until retention deletes it. If the same audio fails again in the proxy while a retry is in flight, that retry's result does not mark the clip recovered, so the newer failure stays pending. A failed or empty retry leaves it pending, prints the reason and exits with code 1. |
| `vocab.py usage` | how often you say each term, and which terms are past a route's `vocab_max` |
| `vocab.py suggest --min 2` | likely names, spelling variants, and phrases close to a vocabulary term but not exact, ranked by how many dictations contain them. Before the first logged request, it reports an empty history. |
| `vocab.py add "Term"` | adds a term to `vocabulary.txt`, and warns when a route's `vocab_max` leaves the new term out. It uses the config named by `PROXY_CONFIG` when that is set. |
| `shootout.py sheet` | prints the scripts to read aloud |
| `shootout.py import` | labels your latest recordings as shootout clips |
| `shootout.py run` | sends the clips through every route and scores the results |
| `probe_options.py` | checks which OpenRouter provider options have an effect |

<details>
<summary><b>Running a model shootout on your own voice</b></summary>
<br>

[`shootout/scripts.yaml`](shootout/scripts.yaml) holds 7 scripts. Five are short commands, one is a 15 second clip with a self-correction, and one is a 55 second paragraph. Each script stores the ideal transcript.

1. Set `logging.save_audio: true`, then print the scripts with `shootout.py sheet`.
2. Read each script in Spokenly as a separate recording, in order.
3. Run `shootout.py import` to label your last 7 recordings. Add `--skip N` if you dictated more afterwards, or `--ids mid1` to redo one script.
4. Run `shootout.py run --repeat 3`. Add `--backend native` or `--routes assembly gpt` to narrow the run.

The scorer reports word error rate, fillers kept, vocabulary terms missed and forbidden words or phrases, such as "Tuesday" in "Tuesday, no, Wednesday". It ignores case, punctuation, "3 PM" against "3 p.m." and "12%" against "12 percent". A forbidden phrase counts only as whole consecutive words, after the same normalization, so "fifteen" also matches "15". Results go to `shootout/results/`, with each clip's audio duration, the billed cost the provider reported and, for AssemblyAI on its own API, an estimated cost from the configured rate. `shootout.py rescore <csv>` scores a saved run again without calling any API.

Scoring keeps Unicode letters and combining marks instead of dropping non-ASCII text. It still splits on spaces and punctuation, so it is not a language-specific word segmenter for scripts such as Chinese. English number and filler normalization remains English-specific. A nonempty reference with no word tokens is rejected before transcription.

Each run gets a unique CSV, and every completed result is flushed to disk immediately. A matching JSON file records `running`, `completed`, `interrupted`, or `failed`. Ctrl+C preserves completed rows; after a forced process exit, the state may still say `running`. Interrupted runs are not resumed automatically. Inspect or rescore the saved CSV before deciding which requests to repeat.

Imports check all source recordings and copy replacements into a temporary directory before replacing existing clips. Missing recordings or a failed copy leave the previous clips intact. Imports keep non-audio files, such as notes beside a clip. Runs reject unknown routes, unavailable backend settings and a repeat count below 1 before contacting providers. They warm only the selected backends.

</details>

## Run it in the background

A Task Scheduler task starts the proxy at login with `pythonw`, so no window opens. It doesn't need admin rights.

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install-autostart.ps1     # register and start
powershell -ExecutionPolicy Bypass -File scripts\proxyctl.ps1 restart      # or start, stop, status
powershell -ExecutionPolicy Bypass -File scripts\uninstall-autostart.ps1   # remove
```

Restart the proxy after you change `.env` or the code. The proxy writes its log to `data\proxy.log`, one file per day.

`http://127.0.0.1:8765/health` reports two things. `status` is `ok` while the process and its background tasks run, and `degraded` when one of those tasks has stopped. `route_readiness` lists each route with `ready: false` and the missing variable's name when its active backend started without a key. A missing key doesn't change `status`, so the watchdog doesn't restart the proxy over it. The proxy also logs a warning for each such route at startup and after each config reload. Provider clients keep their startup credentials, so restart the proxy after you add a key.

`proxyctl.ps1 start` and `restart` wait up to 20 seconds for `/health` to answer instead of a fixed pause. `status` exits with code 0 when the proxy is up, 1 when it doesn't answer and 2 when it answers but a background task has stopped. It also lists routes that aren't ready. Pass `-Address ::1` and the configured `-Port` when the server uses a nondefault loopback address or port. If the proxy fails to start, for example because of an invalid `config.yaml`, the error goes to `data\proxy.log` and `proxyctl.ps1` exits with code 1.

An explicit `stop` writes a task-specific pause marker under `data\watchdog-pauses` before stopping the proxy and any in-flight watchdog task. Scheduled watchdog checks then leave that task stopped, including after a port change. Explicit `start` or `restart` clears its marker. Other task names have independent markers. This pauses watchdog recovery; it does not disable the proxy task's existing logon trigger.

The proxy raises its CPU priority to above normal and its memory priority to normal when it starts. Task Scheduler's default runs tasks at below normal, with low memory and disk priority, and `install-autostart.ps1` now registers the task at normal priority instead. Run it again to update a task from an older version. At the old default, a busy machine could delay a dictation: with four busy processes on the same two cores, the slowest of 50 test requests took 5.1 s in the proxy at below normal and 3.9 ms at above normal.

`install-autostart.ps1 -Watchdog` also registers a second task that calls `/health` every 5 minutes. It only looks at `status`, so a route without a key never triggers a restart. If the proxy task isn't running, the watchdog starts it and waits up to 60 seconds for `/health`. If the task is running but the proxy doesn't answer or reports `degraded`, the watchdog waits for 3 failed checks in a row, which is 15 minutes, then ends and starts the task. It restarts at most once every 30 minutes and shows at most one notification an hour. It keeps its counters in `data\watchdog.json` and logs to `data\watchdog.log`. `uninstall-autostart.ps1` removes both tasks.

The proxy shows a Windows notification in these cases:

- A provider rejects your key, runs out of credits or rate-limits you.
- A route on the provider's own API is rejected. The notification says to switch that route back to `openrouter`, which is what you want when free credits run out.
- Three requests in a row fail.
- A config edit is invalid.
- Your OpenRouter key, or the estimated AssemblyAI credit, has less than `credit.low_usd` left.
- A background task such as the config watcher or keep-warm fails. `/health` then reports `degraded` and names the stopped task.

You get at most one notification of each kind every 10 minutes.

When a request fails, Spokenly shows the proxy's error. The proxy never retries on a different route, so a failure stays visible.

| Status | Cause |
|---|---|
| `400` | the audio is missing, empty or unreadable |
| `401` | Spokenly sent the wrong `PROXY_API_KEY` |
| `403` | the request came from a web page, because it had an `Origin` header, or used a host other than `127.0.0.1`, `localhost` or `[::1]` with the proxy's port |
| `500` | an API key is missing from `.env`, or the proxy hit an internal error |
| `501` | the route is set to `backend: native` but has no `native:` block |
| `502` | the provider returned an error, which the message includes |
| `504` | the provider took longer than the time limit set under `timeouts` |

## Privacy

- The proxy listens only on a configured loopback address and refuses to start on any other address. It rejects requests from web pages, so a site open in your browser can't spend your credits through it.
- API keys stay in `.env`. The log redacts `Authorization` headers.
- The proxy saves audio only when `save_audio` is on, when a request fails, or when a clip over 2 seconds comes back empty. Failed clips go to `data/failed` so `retry.py` can send them again. If the same audio fails again on the same route and language, the proxy reuses the saved file and marks it pending again. Each such failure raises a generation number in the `.json` file, and a retry only changes the status when the generation it read before sending is still the current one. Updates from the proxy, retries and retention share a directory lock. The proxy deletes recordings, log rows and log files after 7 days.
- Git ignores `.env`, `vocabulary.txt`, `data/` and your shootout recordings.

## Project layout

```text
proxy/
  app.py          endpoints, request logging, config reload, keep-warm
  backends.py     OpenRouter, AssemblyAI and Azure clients with pooled connections
  connections.py  provider addresses and connection checks
  priority.py     process priority on Windows
  translate.py    converts requests and responses between OpenAI and provider formats
  audio.py        format detection, WAV details, FLAC encoding
  notify.py       Windows notifications
  scoring.py      word error rate, filler and vocabulary scoring
  storage.py      SQLite request log and lifetime usage totals
  usage.py        AssemblyAI cost and credit estimates
  failed.py       failed clips and their recovery state
  retention.py    deletes old recordings and log rows
scripts/          stats, vocabulary, shootout, option probe, auto-start
shootout/         reading scripts. Your recordings and results stay out of git.
docs/             README graphics and the script that draws them
tests/            translation and end-to-end tests against mocked providers
```

Install the test tools with `.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt -c constraints.txt`, then run the tests with `.\.venv\Scripts\python.exe -m pytest -q tests` and the linter with `.\.venv\Scripts\python.exe -m ruff check .`. `constraints.txt` holds the exact versions the tests last passed with, so an upgrade happens only when you refresh it. Tests use a temporary working directory and config root, ignore `.env` and inherited provider keys, and reject unmocked HTTPX requests. Pull requests run the linter and the suite with a coverage report on Windows with Python 3.13 and Linux with Python 3.12. The Windows job also exercises the PowerShell controller with stub commands.

To redraw the graphics after changing the numbers in [`docs/build_assets.py`](docs/build_assets.py), run `.\.venv\Scripts\python.exe docs\build_assets.py`.

## FAQ

<details>
<summary><b>Does it run on macOS or Linux?</b></summary>
<br>

The proxy is plain Python, so it should. Auto-start, notifications and the PowerShell scripts only work on Windows. On other systems, start it with your own service manager.

</details>

<details>
<summary><b>Why not use Spokenly's built-in providers?</b></summary>
<br>

Spokenly can't send provider options such as MAI-Transcribe's clean style or a per-provider vocabulary. It also doesn't let you choose the upload format, region or backend. With those settings, AssemblyAI got 1.8 to 3.2 times faster on my recordings.

</details>

<details>
<summary><b>Why does MAI-Transcribe sometimes take 10 seconds or more?</b></summary>
<br>

For those requests, OpenRouter's own latency figure was just as long, so the delay happened at the provider. MAI-Transcribe 2 is still in preview. The proxy can't speed those requests up. If they bother you, use `assembly`, which is generally the better model anyway.

</details>

## License

[MIT](LICENSE). This project isn't affiliated with Spokenly, OpenRouter, AssemblyAI, Microsoft, OpenAI or any other provider named here. The names only describe compatibility.
