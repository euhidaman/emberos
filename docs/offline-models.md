# Offline model packs

Windows, macOS, and Linux use the same catalog, model import, and runtime trust checks. Startup and manual program controls use no model weights. CPU execution is the default. The service uses no GPU detector during startup.

## Install from local media

Follow the [quick start](../README.md#quick-start). Stop the service before setup. Use local wheels and native Python 3.11 for your OS and CPU architecture. Windows needs pywin32 for runtime file permissions and process limits. Windows and macOS need psutil for process checks. Linux uses native process interfaces.

## Publisher catalog

The version 1 catalog resides in `emberos/model_catalog.json`. It contains the publisher repository, immutable revision, filename, byte count, SHA-256, license, runtime, and role. The service reads this installed catalog. A model pack cannot supply its own trust metadata.

| Family | Publisher repository | Bytes | License | Required runtime |
|---|---|---:|---|---|
| `needle-3` | `Cactus-Compute/needle3` | 35,335,380 | Apache-2.0 | Cactus |
| `bonsai-1.7b` | `prism-ml/Bonsai-1.7B-gguf` | 248,302,272 | Apache-2.0 | llama.cpp with Q1_0 support |
| `smollm2-360m` | `HuggingFaceTB/SmolLM2-360M-Instruct-GGUF` | 386,404,992 | Apache-2.0 | llama.cpp |
| `qwen3-0.6b` | `Qwen/Qwen3-0.6B-GGUF` | 639,446,688 | Apache-2.0 | llama.cpp |
| `bonsai-2-2b` | `prism-ml/Ternary-Bonsai-2-2B-gguf` | 546,689,504 | Apache-2.0 | llama.cpp with Q2_0 support |
| `bitnet` | `microsoft/bitnet-b1.58-2B-4T-gguf` | 1,187,801,280 | MIT | BitNet |

The publisher repository and revision identify the source for each model. Retain the publisher license text, copyright notices, and attribution notices with the original release materials.

For Apache-2.0 redistribution, supply the license text and applicable NOTICE file. Retain applicable copyright, patent, trademark, and attribution notices. Identify modified files if you distribute modifications. Follow the license terms for trademarks and patents. For MIT redistribution, include the original copyright and permission notice with copies or substantial portions of the model.

The supplied catalog metadata contains license identifiers. Obtain the complete publisher notices with the corresponding immutable revisions. Keep runtime and native library licenses with their separate release materials. EmberOS distributes the catalog metadata without model weights or native runtime binaries.

## Import and verify model data

Use the selected Python interpreter from the project directory. On Windows, use `env\venv\Scripts\python.exe` or the existing embedded interpreter. On macOS and Linux, use `env/venv/bin/python`.

1. List the publisher catalog.
2. Obtain the exact catalog file on local media with its publisher license materials.
3. Verify the file against the catalog.
4. Import the file into the configured model pack directory.
5. Approve a compatible native release separately.

Set `EMBER_MODEL_FILE` to the exact file on the local media. Use its canonical path. Set `EMBER_MODEL_FAMILY` to its catalog family.

```powershell
$EmberPython = ".\env\python-embed\python.exe"
if (-not (Test-Path $EmberPython)) { $EmberPython = ".\env\venv\Scripts\python.exe" }
& $EmberPython -B -m emberos.model_packs catalog
& $EmberPython -B -m emberos.model_packs verify $env:EMBER_MODEL_FAMILY $env:EMBER_MODEL_FILE
& $EmberPython -B -m emberos.model_packs install $env:EMBER_MODEL_FAMILY $env:EMBER_MODEL_FILE
```

```sh
env/venv/bin/python -B -m emberos.model_packs catalog
env/venv/bin/python -B -m emberos.model_packs verify "$EMBER_MODEL_FAMILY" "$EMBER_MODEL_FILE"
env/venv/bin/python -B -m emberos.model_packs install "$EMBER_MODEL_FAMILY" "$EMBER_MODEL_FILE"
```

The import copies only the catalog file. It checks the filename, byte count, SHA-256, and file identity. It rejects symbolic links, hard links, and path traversal. GGUF files also require a valid header and bounded metadata. The verifier reports the actual GGUF architecture and file type.

The import publishes the verified copy as a read-only file. It uses the directory `models/packs/FAMILY` by default. The catalog supplies the filename. An existing valid import stays available. An invalid or writable import requires a fresh import to a vacant model pack directory.

Needle 3 uses the native `.cact` data format and the pinned Cactus 4.2.2 CPU library. Use the separate `install-cactus` command to import its local wheel. See the [Needle acceptance instructions](#needle-3). A GGUF text runtime accepts text model packs only.

SmolLM2 and Qwen3 use standard llama.cpp text releases. Bonsai needs a release with explicit Q1_0 or Q2_0 support. BitNet needs a compatible BitNet release. The service also checks the configured legacy BitNet file against the same catalog. Its former executable search paths and unsigned packs confer no runtime trust.

## Approve a native CPU release

The release maintainer must verify the native runtime on the target OS, CPU instruction set, and exact catalog model. Use a CPU-only build without mandatory accelerator libraries. Use a baseline build for the supported CPU. Check the actual instruction requirements before approval.

The release must support the model architecture, tensor format, chat template, context, and server API. For Bonsai, confirm the corresponding quantization support explicitly. Check the actual model response and memory use. The source revision alone cannot establish native compatibility.

Obtain the native release, its license materials, and its verified `runtime.json` manifest through a trusted release process. Obtain the SHA-256 of that manifest through an independent trusted source. A digest from the same untrusted media cannot establish executable trust. No approved native release digest is supplied with EmberOS in this milestone.

The trusted release manifest uses the following fields.

| Field | Required value |
|---|---|
| `version` | Integer `1` |
| `runtime` | `llama.cpp`, `llama.cpp-q1_0`, `llama.cpp-q2_0`, or `bitnet` |
| `backend` | `cpu` or `cuda` |
| `revision` | Immutable runtime source commit (40 lowercase hexadecimal characters) |
| `os` | `windows`, `macos`, or `linux` |
| `arch` | `x86_64` or `arm64` |
| `files` | Object with flat native filenames and their exact `bytes` and `sha256` values |
| `models` | Object keyed by catalog family with exact model support records |

The server filename is `llama-server.exe` on Windows or `llama-server` on macOS and Linux. Include every required non-system native library in `files`. Use the correct native library suffix. The runtime must resolve its dependencies from its release directory or the trusted OS libraries.

Each model support record contains the following fields.

| Field | Required value |
|---|---|
| `sha256` | Exact model digest from the installed publisher catalog |
| `architecture` | Actual GGUF `general.architecture` value |
| `file_type` | Actual GGUF `general.file_type` integer or JSON `null` if absent |
| `memory_mib` | Verified upper estimate for the configured context and thread limits |
| `device_memory_mib` | Required device memory in MiB for CUDA releases only |

Use the output from the model verifier to identify the GGUF metadata. Obtain memory and compatibility evidence from a permitted native model run. File size alone cannot establish the required memory or model quality.

The native server must accept the model, loopback, context, thread, batch, slot, GPU layer, and API key file arguments. It must provide `/health` and `/v1/chat/completions`. It must reject unauthenticated completion requests. The release must use the server process for inference without child processes.

**Caution.** The runtime approval permits native code execution on your computer. Use only a release that you trust. Keep the independent manifest digest separate from the model pack.

1. Set `EMBER_RUNTIME_RELEASE` to the native release directory on local media.
2. Set `EMBER_RUNTIME_SHA256` to the independently trusted manifest digest.
3. Run the explicit approval command.
4. Check that the command succeeds before you start the service.

```powershell
& $EmberPython -B -m emberos.model_packs install-runtime $env:EMBER_RUNTIME_RELEASE --sha256 $env:EMBER_RUNTIME_SHA256
```

```sh
env/venv/bin/python -B -m emberos.model_packs install-runtime "$EMBER_RUNTIME_RELEASE" --sha256 "$EMBER_RUNTIME_SHA256"
```

The command verifies the manifest digest, OS, CPU architecture, executable format, file sizes, and file digests. It copies only the listed native files. It does not execute them. It records the approved digest in the private installation directory `data/model-runtimes`.

The service accepts only releases with an approval record in this directory. Language-driven file operations cannot change the approval files or installed catalog. The same OS user controls the local installation and its trust records.

The Windows setup also accepts local BitNet data and release files.

```powershell
.\scripts\windows\setup.ps1 -OfflineWheels $env:EMBER_WHEELS -CpuOnly -InstallBitNet -BitNetModel $env:EMBER_MODEL_FILE -RuntimeDirectory $env:EMBER_RUNTIME_RELEASE -RuntimeSha256 $env:EMBER_RUNTIME_SHA256
```

The legacy `-RebuildBitNet` option reports the requirement for a separately verified native release. No setup command downloads weights or builds from an unpinned remote source.

## Configuration and resource limits

Set these fields in `config/default.json` or the `[llm]` section of `config/emberos.toml`.

| Field | Default and purpose |
|---|---|
| `model_family` | `auto` can select Needle for an independent bounded request. Text packs follow compatible pack size. |
| `model_pack_dir` | `models/packs` |
| `model_timeout_seconds` | 120 seconds for file checks, startup, and inference |
| `model_memory_mib` | 3,072 MiB for the model process |
| `context_size` | 4,096 tokens |
| `max_tokens` | 512 tokens for each reply |
| `threads` | Automatic. Use at most two available cores by default |
| `gpu_mode` and `gpu_layers` | `cpu` and `0` |

An explicit family restricts model selection. A custom BitNet path retains priority in automatic mode if its verified data and runtime fit. The service checks the actual available memory before startup.

For each completion, the service copies the verified files into a private directory on installation storage. It checks model identity, runtime approval, and file digests before launch. For text packs, it also checks that the GGUF metadata matches the approved release. Allow free disk space for one additional copy of the selected model and native release.

The service uses one native process and one inference slot. Linux applies an address-space limit to CPU execution. Windows uses a job object with one active process and a process memory limit. The service checks resident memory and child processes during inference. These checks have finite intervals.

Pause suspends the owned text process. A pause invalidates the Needle proposal and releases its worker. The deadline continues during Pause. Stop, completion, or failure releases the native process and its temporary files. An abrupt system or service termination can leave private launch copies. Remove abandoned `.launch-*` directories from `data/model-runtimes` only when all EmberOS processes have stopped.

The optional CUDA release has its own independent approval and memory evidence. To opt in, set `EMBEROS_ENABLE_CUDA=1`, `gpu_mode="cuda"`, and a positive `gpu_layers`. Keep the verified CPU release installed. The service checks the native device report and available device memory before it uses CUDA.

A failed text accelerator attempt can retry on the verified CPU runtime within the same deadline. The task and approval state stay valid. Only a complete assistant reply reaches the action policy.

Text inference uses an authenticated loopback connection to the owned child. The connected socket check precedes the transmission of the key or request. Needle uses a private pipe. Runtime environment variables cannot select a remote model or inject an unapproved library.

The embedding capability requires its own verified catalog and runtime. `EMBEROS_EMBEDDING_PATH` cannot activate an uncataloged model. SQLite memory remains available.

## Text capability selection

The local text model receives a directory of capabilities from the live registry. The directory includes compact descriptions of the available tools.

If the descriptions exceed the input budget or reduce available history, the initial directory can contain group names and tool names alone. The model can request the descriptions of a group. The model can also request up to eight exact tool schemas.

Each tool list replaces the previous schema offer. The interpreter permits at most five model calls per pass under its supplied deadline. It preserves the complete latest request. It rejects an offer that would omit history records from an earlier call.

The model can answer, ask a question, request capabilities, or propose typed steps. The registry validates each proposal against the full schemas in the current offer. The service checks the policy, current targets, permissions, task identity, and approval before effects.

Candidate scores cannot give permission to execute a tool. The [optional MiniLM ranker](#optional-semantic-retrieval) works only with Needle. It does not supply general embeddings or replace the text model. The host has yet to verify an alternative instruction model.

## Needle 3

Needle 3 can propose one typed action with the pinned Cactus 4.2.2 CPU library. It uses a private pipe. The text runtime accepts GGUF packs. The Cactus worker accepts the exact catalog file in native .cact format.

Each Needle proposal requires a preview and an exact user approval. This rule also applies to reads and system metrics. The preview shows the capability description and effective arguments. For example, the CPU capability supplies current data only. The registry, target, permission, and task identity checks remain active at approval and dispatch.

### Offline preparation

Use the installed [Cactus runtime manifest](../emberos/needle_runtimes.json) to identify the pinned wheel for your OS and architecture.

Use the native 64-bit Python 3.11 interpreter. Use a disposable project copy for tests. The available wheel pins target Windows, Linux, and macOS 11 or later on x86-64 and ARM64. Use the correct wheel for the interpreter architecture.

Windows requires the local pywin32 and psutil packages. macOS requires the local psutil package. Linux requires the native process interfaces in the supported kernel and Python. Use the normal offline dependencies for the shared service.

1. Obtain the pinned wheel, the catalog weight file, and the publisher license materials from authorized local media.
2. Set `EMBER_NEEDLE_FILE` to the canonical path of the weight file.
3. Set `EMBER_CACTUS_WHEEL` to the canonical path of the wheel.
4. Run the catalog verifier and both import commands with the local interpreter.

Windows, with the native virtual environment

~~~powershell
$EmberPython = ".\env\venv\Scripts\python.exe"
if (Test-Path ".\env\python-embed\python.exe") { $EmberPython = ".\env\python-embed\python.exe" }
& $EmberPython -B -m emberos.model_packs verify needle-3 $env:EMBER_NEEDLE_FILE
& $EmberPython -B -m emberos.model_packs install needle-3 $env:EMBER_NEEDLE_FILE
& $EmberPython -B -m emberos.model_packs install-cactus $env:EMBER_CACTUS_WHEEL
~~~

macOS and Linux

~~~sh
env/venv/bin/python -B -m emberos.model_packs verify needle-3 "$EMBER_NEEDLE_FILE"
env/venv/bin/python -B -m emberos.model_packs install needle-3 "$EMBER_NEEDLE_FILE"
env/venv/bin/python -B -m emberos.model_packs install-cactus "$EMBER_CACTUS_WHEEL"
~~~

The Cactus import stores the verified wheel as read-only data. The service extracts only the exact native member. It executes the installed EmberOS worker with Python isolation flags. The worker uses no wheel Python code or tool callbacks.

5. Set the following values in the disposable copy of `config/emberos.toml`.

~~~toml
[llm]
model_family = "needle-3"
gpu_mode = "cpu"
gpu_layers = 0
threads = 2
model_memory_mib = 768
model_timeout_seconds = 120
~~~

In automatic mode, the service can select the installed Needle pack for an independent short request. An explicit family or custom BitNet path retains its configured selection. A local text model supplies conversation context, document analysis, answers, and complex plans. Use New conversation in the desktop or the CLI when the service is idle to start an independent request. The database retains earlier records.

If context is necessary, the service reports the text model requirement. A failed or uncertain Needle result never causes another model attempt.

Needle permits up to 2,048 UTF-8 bytes per request and 256 live capabilities. The worker ranks the live capabilities with local embeddings. It offers at most six schemas and accepts one validated call. It limits the native output to 192 tokens.

Both rankers use the name and description of each tool with parameters. For a tool without parameters, they use its description alone. The model still receives the original names and full schemas. If a tool has no parameters, its proposal must match the first tool in the rank order. A mismatch causes a request for clarification. A match cannot create a proposal.

Needle checks each proposed path against the request before the service inspects the target.

1. Include the full local path of each file or folder in the request.
2. Separate each path from other text with spaces or quotes.
3. If Needle asks for clarification, start a new conversation.
4. Submit the complete request again with the necessary details.

The Cactus process has a maximum budget of 768 MiB, subject to the configured limit and actual available memory. The preflight budget is an engineering limit. The minimum RAM requirement remains unverified.

The worker uses a private directory before it opens the native library. Linux and Windows limit CPU affinity to at most two allowed CPUs. POSIX limits CPU time. Linux also limits the address space. Windows applies a job memory and process limit before the pipe frame.

macOS uses resident memory checks and the CPU time limit. The macOS checks have finite intervals because the OS reserves large virtual address ranges for system libraries.

On Linux, the memory monitor can retry a missing `VmRSS` field in the process status. The retry limit is 50 ms. The wait interval is at most 5 ms. The monitor checks Stop and the request deadline during each retry. It requires a valid sample or a confirmed process exit. Other inspection errors stop the request.

A pause invalidates the pending Needle proposal. The native worker exits before the service waits at the pause boundary. Stop and task identity checks apply before the pipe frame and before preview publication. After abrupt service exit, private `.needle-*` directories can remain in the Cactus pack directory. Remove abandoned launch copies only after all EmberOS processes stop.

### Optional semantic retrieval

Needle uses its own embeddings by default. The optional MiniLM model ranks live tool descriptions on the CPU. It supplies up to six candidates to Needle. A rank cannot approve or execute a tool.

**Caution.** Tests found incorrect proposals with both methods. Check the action, target and arguments before approval.

1. Install the approved CPU wheels for `numpy`, `onnxruntime` and `tokenizers` in the selected Python environment.
2. Obtain the two verified files from approved local media for `all-MiniLM-L6-v2`, revision `751bff37182d3f1213fa05d7196b954e230abad9`.
3. Put `tokenizer.json` and `onnx/model_quantized.onnx` under one local directory.
4. Set `needle_embedding_dir` in the `[llm]` section of `config/emberos.toml` to that directory.
5. Restart the service.

The service checks file sizes and SHA-256 values against `EMBEDDING_FILES` in `emberos/needle.py`. The worker accepts at most 256 tokens per input, inclusive of special tokens. It requests a shorter query if the input exceeds this limit. It does not truncate requests. The same process limits apply to both methods.

If verification fails, the request stops. To restore the default method, set `needle_embedding_dir = ""` and restart the service. The installer does not supply this model or its optional packages.

See the [native model tests](verification.md#native-smoke-procedure-for-models) for acceptance checks.

## CPU OCR packs

The optional OCR adapter uses a local CPU Tesseract executable and a pretrained LSTM traineddata file. The service requires two independent trust records. A model pack cannot grant trust to its own files.

The clean installation has no approved OCR catalog or runtime. Obtain verified open-license publisher data and a compatible CPU release on an authorized computer. Transfer them on local media. Keep the publisher catalog and the approved runtime manifest separate from the model file.

The OCR catalog is a version 1 JSON document with these fields.

| Field | Requirement |
| --- | --- |
| `version` | Integer 1 |
| `repository` | Hugging Face publisher repository |
| `revision` | Immutable 40-character publisher commit ID |
| `filename` | The exact language name with the suffix `.traineddata` |
| `bytes` | Exact positive byte count, at most 128 MiB |
| `sha256` | Publisher file SHA-256 digest |
| `license` | `apache-2.0` or `mit` |
| `format` | `tesseract-lstm` |
| `language` | Verified Tesseract language identifier |

The independent runtime release directory contains a version 1 `runtime.json` file. Include the exact native binary and required native libraries in the directory.

| Field | Requirement |
| --- | --- |
| `version` | Integer 1 |
| `runtime` | `tesseract` |
| `backend` | `cpu` |
| `revision` | Immutable 40-character runtime source commit ID |
| `os` | `windows`, `macos`, or `linux` |
| `arch` | `x86_64` or `arm64` |
| `license` | `apache-2.0` or `mit` |
| `files` | Native filenames with exact `bytes` and `sha256` fields |
| `model_sha256` | Exact approved traineddata digest |
| `memory_mib` | Verified runtime budget from 128 to 512 MiB |

The file map must include `tesseract.exe` on Windows or `tesseract` on macOS and Linux. The total runtime size must be at most 256 MiB. Use a CPU-only release that has no accelerator dependency. Verify the architecture, model compatibility, licenses, and actual CPU resource use before you approve a release.

1. Set EMBER_OCR_CATALOG to the separate trusted catalog file on local media.
2. Set EMBER_OCR_MODEL to the exact traineddata file.
3. Set EMBER_OCR_RUNTIME to the native runtime release directory.
4. Set EMBER_OCR_CATALOG_SHA256 to the independently verified catalog digest.
5. Set EMBER_OCR_RUNTIME_SHA256 to the independently verified runtime manifest digest.
6. Run the import command.

```sh
python -B -m emberos.perception_ocr "$EMBER_OCR_CATALOG" "$EMBER_OCR_MODEL" "$EMBER_OCR_RUNTIME" --catalog-sha256 "$EMBER_OCR_CATALOG_SHA256" --runtime-sha256 "$EMBER_OCR_RUNTIME_SHA256"
```

In PowerShell, use the selected Python executable and the corresponding environment variables.

```powershell
& $EmberPython -B -m emberos.perception_ocr $env:EMBER_OCR_CATALOG $env:EMBER_OCR_MODEL $env:EMBER_OCR_RUNTIME --catalog-sha256 $env:EMBER_OCR_CATALOG_SHA256 --runtime-sha256 $env:EMBER_OCR_RUNTIME_SHA256
```

The import verifies file digests, sizes, native binary types, the traineddata component table, and the trusted compatibility record. It copies the files to private local storage. It executes no native program. The service verifies and stages the approved files again before use.

Use the native OS controls to make a non-private PNG or JPEG image. Share only the necessary crop. The source image must be at most 8 MiB and 8 million pixels. The crop must be at most 2 million pixels. Save an upright image before you select crop bounds.

```sh
python -B -m emberos.cli desktop-scope crop --image "$EMBER_IMAGE" --bounds "$X" "$Y" "$WIDTH" "$HEIGHT" --non-private
python -B -m emberos.cli operation ocr_shared_crop
```

Specify the absolute path to the image and the crop bounds in pixels. Review and approve the exact scope. The service checks the source identity. A local decoder removes metadata and flattens transparent pixels onto a white surface. The decoder has a 5-second limit and a 256 MiB resident-memory limit. The service sends only the cropped pixels to the approved CPU runtime. The runtime has a 20-second limit, a bounded thread count, and an 8 KiB text limit. The service removes the temporary crop after the request.

OCR text is untrusted observation data. It cannot authorize an action or identify a native control. Optional cropped vision requires a compatible verified vision catalog and runtime. That capability remains unavailable.
