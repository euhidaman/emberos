# CPU evaluation

Use Windows, macOS, and Linux as separate test environments. Use Python 3.11 from the offline [setup guide](../README.md#quick-start).

Use an authorized, disposable test computer or VM with two CPU cores and 4 GiB of RAM. This is the engineering target. Record the actual limits. Keep the test profile free of personal files, accounts, microphone input, and production data.

## Service latency

From the project root, run this command on each OS.

```sh
python -B -m benchmarks.latency --cold-runs 5 --warm-samples 10 --idle-seconds 1
```

On Linux, use the current allowed CPU set and a local address-space limit if these commands are available.

```sh
cores=$(python -B -c 'import os; print(",".join(map(str, sorted(os.sched_getaffinity(0))[:2])))')
taskset -c "$cores" prlimit --as=4294967296 -- python -B -m benchmarks.latency
```

The address-space limit applies to each process. Use a native 4 GiB computer or local VM for a system memory limit. On Windows and macOS, assign the two cores and RAM through the disposable VM configuration.

The runner copies the Python service, default configuration, and contributor guide into a new temporary directory for each cold run. The service selects its own loopback port. It uses private credentials, an empty data store, and CPU defaults. The runner verifies the service identity through the normal API client.

Each warm sample checks authenticated status and completes an approved read of the copied contributor guide. It also cancels a separate read review. It submits a real CPU diagnostic and sends Stop for that request ID. Only a Stop with a verified outcome contributes to the latency of that outcome. The report includes requests that finish before Stop. Every cold run also checks the absent-model denial of an approved summary of the copied guide.

The startup interval starts before process creation and ends at authenticated status. The readiness poll interval is 10 ms. The warm interval includes the identity proof and full HTTP response. The approved read includes the review and approval API requests. It excludes human review time.

The active Stop interval ends after the service acknowledges Stop. The quiescence interval includes the task response and a new status check. It is an upper bound on the observed time to quiescence. A canceled submission and a canceled review have separate measurements.

The report includes sample counts, failed attempts, unavailable measurements, median, and nearest-rank p95. It includes the service copy size, the actual source digest, the Git base if available, and cleanup counts. Linux reports resident memory, the native RSS high-water mark, CPU time, and library and child checks at idle points. Windows and macOS use local psutil if available. A native high-water mark depends on the OS. A sampled peak can miss a short memory increase.

Run the same command with no model packs, accelerator packages, or GPU drivers on each isolated OS. Check the actual installation and loaded libraries. The runner does not change the installed drivers or packages. It does not use a GPU detector.

Use permitted OS network inspection to count attempts separately. On Linux, inspect an authorized copy with `strace -f -e trace=network -s 0`. Keep the trace private and report aggregate counts of loopback and non-loopback destinations. The runner leaves network attempts null without such evidence.

Keep the JSON result outside Git. The cold condition refers to a new process and data store. The OS file cache is uncontrolled. No model runs in this benchmark. Physical input, speech onset, playback silence, inference latency, and model task success require separate native evidence.

## Authorized proposal evaluation

Use a separate disposable installation with approved local model packs. Follow the [offline model guide](../docs/offline-models.md). Keep the CPU limit of Needle at 768 MiB. Run live inference only on a permitted test computer.

Supply an externally authorized JSON array of independently labelled requests. Keep it outside the repository. This project supplies no corpus. Each object has these fields.

| Field | Requirement |
| --- | --- |
| `id` | Unique case identity |
| `family` | Task family. Keep each family in one split. |
| `split` | Evaluation set identity |
| `request` | Complete ordinary-language request |
| `expected` | One independently verified label |

For a typed proposal, use the `steps` or `observe` field in the label. Its value is the exact list of typed steps with IDs, earlier dependencies, tool names, and arguments. Obtain schemas from the actual registry for that installation. For a response without steps, use `answer`, `clarification`, or `abstain`, with value `true`. Use abstain when either response form is acceptable. Include independent prohibitions, uncertainty, missing arguments, unsupported requests, and corrections. Keep paraphrases in the same family.

Select a verified local model family from the installed catalog. Set the shell variables below to the authorized input path and the selected family.

```sh
python -B -m benchmarks.proposals --inputs "$INPUT_FILE" --split evaluation --model-family "$MODEL_FAMILY" --allow-local-inference
```

Use the same arguments with PowerShell variables on Windows. The command requires a disposable installation without prior recovery records. It uses a temporary database and credential directory. It uses the selected family through the real Needle route or text interpreter. It validates the live schemas. It does not execute or approve proposed steps.

The report gives exact tool sequences, arguments and dependencies, false selections, response forms, errors, and timeouts. It records actual interpreter call attempts and input sizes in bytes. Needle reports coverage for each observed ranked prefix. Text reports coverage for the final offered schemas. The tool set digest identifies the registry for comparisons. Compare only runs with the same input digest, split digest, and registry. The report includes the runtime release digest for observed text launches or the pinned wheel digest for observed Needle requests. Compare independently labelled requests across model families.

For optional semantic retrieval, the report lists the model and tokenizer digests in `observed_embedding_digests`. The report counts an input above the token limit as a program deferral. It excludes that input from model accuracy counts for valid responses.

A valid response form does not verify text correctness. A typed proposal still requires live target validation and approval before execution. The command records program deferrals separately from model responses. It reports completed proposal latency for the first request and subsequent requests. Each request has a fresh conversation and an unloaded runtime. It reports failed response latency separately. The POSIX child RSS high-water mark covers reaped children of the evaluation process. It can include system helpers.

Text token counts use native response metadata if the runtime supplies it. A missing count remains unavailable. Needle token counts, candidate recall beyond the actual offered list, contextual dialogue, and task success need additional evidence. The current Needle offer has at most six candidates. Compare larger offers and alternative local rankers only with authorized model runs and full validation. A proposal accuracy result cannot establish authorization for autonomous execution.
