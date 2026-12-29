# Verification and developer checks

Windows, macOS, and Linux are first-class targets. CPU is the default. The engineering target is 2 CPU cores and 4 GiB of RAM. A verified minimum remains pending.

Use authorized test computers with disposable project copies. Keep personal files, real desktop input, microphone, and accounts outside automated tests. Run live models only on authorized hardware. Record actual results and distinguish static checks from native execution.

Use the Python environment from the [quick start](../README.md#quick-start). In the commands below, `python` refers to that interpreter. Historical measurements and notes about fixture tests are in the [milestone record](history/desktop-milestones.md).

## Evidence and gaps

| Capability | Windows | macOS | Linux |
| --- | --- | --- | --- |
| Current-user API and listener proof | DPAPI and WPF native checks pending | Native check pending | Real loopback and POSIX permission checks passed |
| Typed program policy and separate approvals | Native check pending | Native check pending | Real loopback and file effects passed |
| Language interpretation with a verified pack | Unverified | Unverified | Earlier CPU tests exposed selection errors. Current offer boundaries passed model-free checks. Comprehension remains unverified. |
| Model process supervision | Native check pending | Native check pending | Real exit races, Stop, pause, timeouts, memory limits, and child process checks passed. |
| Installed application discovery and launch | Unverified | Unverified | Headless unavailable path only |
| Shared task control and preview cancellation | Native test pending | Native test pending | Real loopback checks passed |
| File recovery | Native test pending | Native test pending | Real file effects, process exits, and exact job recovery passed |
| Memory consent, FTS5, retention, export, and removal | Shared source checks. Native SQLite and CLI tests pending. | Shared source checks. Native SQLite and CLI tests pending. | Real SQLite and authenticated API and CLI checks passed. |
| Idle suggestion schedule, source review, and note recovery | Shared source and XML checks. Native model and idle checks pending. | Shared source checks. Native model and idle checks pending. | Real SQLite recovery, model-free controls, and private X11 idle limit checks passed. Model execution pending. |
| Local memory panel | WPF source check. Native test pending. | Tk source check. Native test pending. | Tk source check. Native test pending. |
| Voice process and absent packs | Native test pending | Native test pending | Actual Python process and CLI checks passed |
| Desktop voice controls | XAML resource check passed. WPF runtime unverified. | Tk runtime unverified | Tk runtime unverified |
| CPU capture, output, and rate conversion | Unverified | Unverified | Unverified |
| CPU speech packs | Unverified | Unverified | The Piper adapter passed both [speech output](#speech-output) checks. Recognition requires separate evidence. |
| Acoustic echo cancellation | Native audio unverified | Native audio unverified | Native filter lifecycle passed. Acoustic effect unverified. |
| ARM64 execution | Unverified | Unverified | Unverified |
| Native window observation and exact target revalidation | UI Automation source check. Native test pending. | Accessibility source check. Native test pending. | Real isolated AT-SPI and X11 checks passed |
| Verified native checkbox actions | UI Automation source check. Native test pending. | Accessibility source check. Native test pending. | Real isolated AT-SPI checkbox actions and result observations passed. Wayland unavailable. |
| Native input takeover | Raw input source check. Native test pending. | HID event counter source check. Native test pending. | Private X11 input event check passed. Physical input hardware unverified. |
| Desktop action recovery | Source check. Native test pending. | Source check. Native test pending. | Real Stop, process crash, durable records, and manual review passed. |
| Native permission checks | Unverified | Unverified | Real headless denial and protected-field denial passed. Wayland pending. |
| CPU OCR of an explicit image crop | Native runtime and model unverified | Native runtime and model unverified | Real crop and trust-boundary checks. OCR execution unverified. |
| Native scope picker | WPF and Tk source checks. Native tests pending. | Tk source check. Native test pending. | Tk source check. Native test pending. |
| Tray or menu access | Native test pending | Source check passed. Native test pending. | Source check passed. Native test pending. |
| Compact task control | WPF XML and source checks passed. Native test pending. | Tk source check passed. Native test pending. | Tk source and loopback checks passed. Native window test pending. |
| CPU latency and Stop evaluation | Native run pending | Native run pending | Real constrained model-free startup, read, Stop, and cleanup measurements passed. |
| Offline package and installer inventory | NSIS and MSI static inventory and icon checks passed. Native builds and installations pending. | Shared source package checks passed on Linux. Native installation pending. | Real source archive, local wheel installation, upgrade, restart, Undo, and removal passed. |
| Installed desktop and optional dependencies | Native Tk, WPF, and tray tests pending. | Native Tk and menu tests pending. | No Tk or pystray in the clean test environment. Explicit failure results observed. |

The Linux integration tests use actual loopback services and copies of project files. Windows and macOS native results remain pending. The earlier Windows prototype evidence applies to its original build.

The host reported CPU test 3178897 with Needle 3 and Cactus 4.2.2. It used 47 live capabilities, two CPU threads, and a 768 MiB child limit. The model selected uptime for a request about recent CPU load. No actions ran. The context check blocked a follow-up. Current model comprehension remains unverified.

The registry offers native observation only after an authenticated manual grant. Native execution currently supports enabled two-state checkboxes. The service requires clear placement and an exact approval for each action. Focus, screen capture, clipboard access, and general input injection remain unavailable. Windows, macOS, and Wayland require native tests of permissions and placement.

### Optional candidate retrieval on Linux

The optional [MiniLM ranker](offline-models.md#optional-semantic-retrieval) improved candidate retrieval in a small Linux CPU test. Both methods still proposed an incorrect tool. Both methods also proposed a tool when the request required deferral. Keep the ranker off by default. Review each proposed action and its arguments.

## Speech checks on a Linux CPU

The reference run used the application from Git tree `50559af489` on 23 December 2026.
Each process could use two CPU cores. Inference used one thread.
These checks cover separate components. They do not establish the success rate of spoken commands.

### Speech detection

The test used 24 spoken digits, 12 clips of read speech and 18 environmental clips.
Each detector received the same 16 kHz mono audio. The test reset the detector before each clip.
All three passes agreed. Each clip counts once.

| Detector | Speech clips with a trigger | Environmental clips with a trigger |
| --- | ---: | ---: |
| EmberOS energy threshold | 34 of 36 | 17 of 18 |
| Silero VAD 6.3 | 36 of 36 | 5 of 18 |
| WebRTC VAD, mode 0 | 36 of 36 | 18 of 18 |

The environmental labels do not exclude incidental voices. The clips lack exact speech onset labels.
A trigger time from the start of a clip cannot establish the delay from speech onset to a pause.

### Speech output

The test used 20 distinct English sentences from the user guide. Each mode had three passes and 60 measured calls.
The table shows the median time for a complete audio buffer after warmup.
The real-time factor equals total elapsed synthesis time divided by total audio duration. Lower values require less time.

| Output path | Median time | Real-time factor |
| --- | ---: | ---: |
| Piper 1.2, LJSpeech medium, application adapter | 155 ms | 0.043 |
| Piper 1.2, LJSpeech high, application adapter | 1,026 ms | 0.286 |
| Kokoro v0.19 INT8, separate engine | 2,076 ms | 0.559 |

These measurements exclude model load and speaker playback. The test did not assess perceived voice quality.

### Check speech boundaries without a microphone

Use authorized public speech in a private directory outside Git. Keep the original pauses and audio levels.
Each file must contain at most 30 seconds of 16 kHz mono PCM with 16 bits per sample.

| File | Required speech |
| --- | --- |
| `quiet.wav` | A quiet phrase below the interruption threshold with at least 1 second of final quiet |
| `lead.wav` | A quiet start of 300 to 800 ms before the strong onset of the same phrase |
| `stream.wav` | A strong onset and speech that ends before the full quiet interval, with a partial 20 ms frame |
| `limit.wav` | A short initial wait and strong speech with an internal pause, then more speech past the 10-second limit |

1. Verify the source and checksum of each file.
2. Set `EMBEROS_VOICE_TEST_AUDIO` to the private directory.
3. Run `python -B -m unittest discover -s tests -p voice_recordings.py -v`.

These tests check the retained samples, interruption threshold, cancellation and incomplete input.
They do not measure microphone latency or recognition accuracy.

### Check complete spoken commands

Use a separate test profile. Keep personal files, private audio and production accounts outside the test.
Use only authorized human recordings. Keep raw audio and transcripts outside Git.

1. Record the model versions, audio format, hardware limits and source revision.
2. Define the intended action, required arguments and expected outcome before each trial.
3. Include requests that require clarification or no action.
4. Pass each clip through the detector, recognizer and local proposal service.
5. Compare each transcript with its reference. Report word errors separately from proposal errors.
6. Check the tool, arguments, target and approval state without automatic execution.
7. Require explicit approval before any permitted effect in an isolated test environment.
8. Verify the outcome independently. Count a correct proposal and a completed task separately.

Measure interruption on hardware with a common clock. Record speech onset, task pause and speaker silence separately.
Report skipped and failed trials with their reasons. Keep microphone and playback results separate from file tests.

## Phase 13 offline package

Use the [package guide](packaging.md) for the source archive, native installer commands, and the native validation matrix.

### Phase 13 observed results

The Git base was `09d588f2aa7cb4b622ec33395209bc21a91af54a` with the Phase 13 changes. The host used Python 3.11.4 and Linux x86-64 with kernel `5.14.0-741.37.1.el9_9.0.1.x86_64`. The CPU was an AMD EPYC 9655. Linux reported 810,951,446,528 bytes of system RAM.

The test used two allowed CPU cores and a 4,294,967,296-byte address-space limit per process. It used private temporary directories and local system wheels. The interpreter used the x86-64-v3 CPU variant. Baseline x86-64 without AVX2 and a native 4 GiB computer remain unverified.

The exact source archive had 93 files. The MSI resource inventory and the generated NSIS file inventory matched all destinations. Four WPF XAML resources and the application manifest passed XML and resource-name checks. The actual blue icon generator supplied the native installer icon. Native NSIS and WiX compilation remain unverified.

The clean-install resource test used an archive of 433,768 bytes. Its SHA-256 digest was `32491f2f618ea722e22acbdde1463f5fdfb9fbb4ba6969cef7dbb6c27acda5bc`. Its payload used 1,486,886 bytes. The local Python environment used 53,229,096 regular file bytes, with symbolic links excluded. These values apply to the measured archive before the final evidence text update.

Setup installed requests 2.34.2, click 8.5.1, rich 15.0.0, prompt-toolkit 3.0.53, psutil 7.0.0, and Pillow 12.3.0. The local wheels had the `+computecanada` build suffix. The actual pip dependency check reported no broken requirements. The clean environment had no Tk, pystray, torch, ONNX Runtime, Cactus, or NVIDIA module. The GUI, compact control, and tray commands each returned exit code 1 with the applicable unavailable-capability message.

### Installed CPU measurements

The installed environment ran the actual latency runner with three cold starts and five warm samples per start. Each idle interval was 1 second. The hash seed was 31 and the time zone was UTC. The service copy digest was `2377f0b8b114c186c20d06bd486e7780073f81411a29da9e82f80f269c1b9ee4`.

| Measurement | Samples | Failures | Median | p95 |
| --- | ---: | ---: | ---: | ---: |
| Startup to authenticated ready (ms) | 3 | 0 | 203.84 | 214.00 |
| Warm authenticated status (ms) | 15 | 0 | 1.16 | 2.33 |
| Approved document read (ms) | 15 | 0 | 8.55 | 29.99 |
| Active Stop acknowledgement (ms) | 8 | 0 | 1.89 | 2.03 |
| Active Stop to observed quiescence (ms) | 8 | 0 | 4.01 | 4.16 |
| Idle CPU seconds per wall second | 3 | 0 | 0 | 0 |
| Idle resident memory (bytes) | 3 | 0 | 38,981,632 | 39,002,112 |
| Peak service resident memory (bytes) | 3 | 0 | 42,782,720 | 42,893,312 |

All 15 Stop attempts succeeded. Seven canceled submissions and eight stopped active diagnostics. All three services exited with code 0 and left zero credential files. Six idle and final process checks found zero direct children and zero mapped libraries with the checked accelerator and model prefixes. The runtime remained stopped.

The separate setup trace recorded four IP binds to loopback and zero IP connection attempts. The final prior-version upgrade trace recorded eight loopback binds, eleven loopback connections, and 75 send calls without an explicit IP destination. Both traces found zero non-loopback IP attempts. The resource measurements do not establish that the host has no accelerator drivers.

### Upgrade and recovery

The upgrade test used a source installation of the actual published base. Its Python environment used the previous offline dependency list. The service saved an approved note from the contributor guide and moved a separate copy after an exact approval.

The portable upgrade replaced 91 package files. It preserved six configuration and data files byte for byte. It retained the Python virtual environment. A second offline setup installed Pillow and passed pip checks. The restarted service rejected the old approval. It returned the original note and restored the moved guide to its exact original contents through Undo.

The removal command deleted 91 package files. All six retained configuration and data files matched their state after recovery. The guide and Python environment remained available. Both service processes exited cleanly. A first test request omitted the required memory revision field. The corrected test passed on a fresh prior-version installation.

A separate regression caused a real POSIX directory permission error during an update. The package tool restored every prior payload file and released the update directory. The next update passed. Other checks covered a missing resource, an existing destination, a redirected file, and an active or interrupted update directory.

### Phase 13 verification status

The published base discovers 284 regression tests. This phase adds nine tests. Three constrained full runs passed 293 tests each. The original interpreter used seed 17 and UTC. The clean-installed interpreter used seed 991 and America/Toronto. The reverse-order run used seed 83, America/Toronto, and a 1 ms thread interval. The focused package, guide, catalog, and Needle suites passed 8, 7, 17, and 25 tests. All 82 Python syntax checks and seven XML checks passed.

The original installer source assertions changed to checks of the generated NSIS inventory. The initial clean-installed suite exposed the absent Pillow dependency. The final base setup includes Pillow. The newer Pillow emitted a warning for the prior icon pixel API. The icon generator now uses RGBA bytes and retains the original alpha and blue color checks. The earlier fixture-based regressions remain in the total.

| Native target | Evidence | Pending checks |
| --- | --- | --- |
| Windows x86-64 and ARM64 | MSI and NSIS inventory, shortcut, icon, and WPF XML checks | Native compile, installation, upgrade, removal, Python and Tk setup, permissions, desktop, voice, and resource measurements |
| macOS x86-64 and ARM64 | Shared portable package and entry point checks on Linux | Native installation, upgrade, removal, permissions, desktop, voice, and resource measurements |
| Linux x86-64 | Actual clean CPU installation, prior-version upgrade, restart, Undo, removal, and latency | Native Tk and tray access, compositor checks for this package, physical audio, absent-driver hardware, and live model inference |
| Linux ARM64 | Portable resource inventory | Native installation, upgrade, removal, desktop, voice, and resource measurements |

No authorized live model, native Windows system, native macOS system, or ARM64 test system was available for this phase. Complete those checks on authorized native computers. Keep the model and physical audio evidence separate from the model-free software controls.

## Phase 12 CPU evaluation

Follow the [benchmark guide](../benchmarks/README.md) for the model-free service runner and authorized model proposals. Run each native command on the matching OS. Keep evaluator evidence separate from service timing and prior fixture regressions.

### Phase 12 observed results

The Linux test used Python 3.11.4 on x86-64 with kernel `5.14.0-741.37.1.el9_9.0.1.x86_64`. The CPU was an AMD EPYC 9655. The host reported 810,951,446,528 bytes of RAM. The test used allowed logical CPUs 0 and 1 and a 4,294,967,296-byte address-space limit per process. The hash seed was 17 and the time zone was UTC.

The Git base was `32265164f478aed9eabbc90f91cd7edde42534e1` with the Phase 12 changes. The copied service source digest was `f6e508203da27e053f4fc8545edd303d681c9a1295580fab60dc4d96ada88cd4`. The source copy used 964,829 bytes. The service used default CPU settings and no model packs. Native runtimes and drivers were unnecessary for these operations.

The command used 10 cold starts, 10 warm samples per process, and a 1-second idle interval. It read the real copied `CONTRIBUTING.md` and compared the full response. It canceled separate read reviews and submitted actual CPU diagnostics. An approved summary request tested the absent-model denial. No destructive operation ran.

| Measurement | Samples | Failures | Median | p95 |
| --- | ---: | ---: | ---: | ---: |
| Startup to authenticated ready (ms) | 10 | 0 | 203.76 | 264.02 |
| Warm authenticated status (ms) | 100 | 0 | 1.10 | 1.41 |
| Read preview (ms) | 100 | 0 | 3.15 | 9.56 |
| Approved document read, full API interval (ms) | 100 | 0 | 8.09 | 23.66 |
| Preview cancel acknowledgement (ms) | 100 | 0 | 1.08 | 1.24 |
| Stop before admission acknowledgement (ms) | 36 | 0 | 1.83 | 1.91 |
| Active Stop acknowledgement (ms) | 64 | 0 | 1.85 | 1.94 |
| Active Stop to observed quiescence (ms) | 64 | 0 | 3.94 | 4.16 |
| Missing model denial after approval (ms) | 10 | 0 | 4.31 | 4.38 |
| Idle CPU seconds per wall second | 10 | 0 | 0 | 0 |
| Idle resident memory (bytes) | 10 | 0 | 40,288,256 | 40,325,120 |
| Peak service resident memory (bytes) | 10 | 0 | 44,091,392 | 44,126,208 |
| Local data and log footprint (bytes) | 10 | 0 | 53,825 | 53,825 |

All 100 Stop attempts canceled their submissions or stopped active diagnostics. All ten services exited with code 0. No credential files remained. Twenty idle and final process checks found zero direct children and zero mapped libraries with the checked prefixes. These prefixes included CUDA, NVIDIA, Vulkan, ONNX Runtime, llama.cpp, and Cactus libraries. Peak memory used the Linux native high-water mark.

A separate network trace used the same source digest, two cold starts, and ten warm samples. It found 5 loopback binds, 100 loopback connect attempts, and 664 send calls without explicit destinations. It found zero non-loopback IP attempts. Both services exited with code 0. The trace stayed in a disposable directory.

### Phase 12 process and interruption checks

The current monitor retains the private leader PID. It retries only a missing RSS field for at most 50 ms. It checks cancellation during the retry. The Linux child has a parent-death signal and a per-process address-space limit. The Needle worker also sets a POSIX CPU time limit. Windows applies the native job limits. macOS uses native process status and RSS checks. Their native behavior remains unverified.

A separate experiment used 64 real Python children. Each child calculated the SHA-256 digest of a copy of the contributor guide. Each had a 256 MiB address-space limit. The experiment observed 59 absent RSS samples. In 49 of those samples, a second liveness check still reported a live child. The monitor made 90 retry checkpoint calls. The maximum observed resource check was 5.076 ms. All 64 children returned code 0 and the parent reaped each child.

The RSS race is real. A persistent missing sample and POSIX CPU time exhaustion remain unverified. Periodic RSS and child checks can miss transient peaks. The existing regressions cover real memory excess, child creation, nonzero exits, timeout, Pause, Stop, stale approval, and recovery.

Before the editorial review, three constrained full regression runs passed 288 tests each. The runs used seeds 17, 991, and 83. The second used America/Toronto. The third used reverse test order and a 1 ms Python thread interval. A fourth run on the final source copy used seed 31 and UTC. It passed all 288 tests. All 80 Python syntax checks passed. The earlier fixture-based tests remain in the regression total.

The existing software voice regressions measured manual Stop acknowledgements of 0.56, 0.64, 0.52, and 0.58 ms. Paused dialogue acknowledgements were 1.02, 1.03, 1.04, and 1.03 ms. The model-free voice process and six software commands took 130.50, 127.12, 140.84, and 172.94 ms. These measurements concern controlled software events. Actual speech onset, acoustic playback silence, microphone, physical input, and inference latency remain unverified.

### Phase 12 local model gaps

The proposal evaluator accepts independently labelled authorized requests. It records actual ranked prefixes, selected schemas, response forms, tool accuracy, native call attempts, and available token counts. It uses the existing verified model routes and executes zero proposed actions. No authorized corpus or permitted live model run was available for this phase. The separate [later comparison](#optional-candidate-retrieval-on-linux) measured tool selection only.

Native Windows, macOS, ARM64, desktop permission, absent-driver installation, and real audio checks remain pending. The Linux address-space limit does not establish a native 4 GiB minimum.

## Phase 11 suggestions and note recovery

Use a disposable service profile and copies of actual project documents. Run the shared checks on Windows, macOS, and Linux.

```sh
python -B -m unittest discover -s tests -p test_memory.py -v
python -B -m unittest discover -s tests -p test_suggestions.py -v
python -B -m unittest discover -s tests -v
```

Repeat these steps on an authorized native desktop with a verified local text pack.

1. Enable consent for notes and conversations.
2. Save a project document as a note through an approved typed operation.
3. Schedule one suggestion for the note.
4. Check that the schedule remains idle while the user interacts with the desktop.
5. Check the schedule on battery power and under CPU or memory pressure.
6. Restore permitted idle and resource conditions.
7. Check the source reference, consent version, expiration, and proposed steps.
8. Change the selected note from a separate local database connection.
9. Check that the service rejects the obsolete suggestion.
10. Schedule another proposal and select Cancel suggestion.
11. Check that the service rejects an acceptance for the canceled ID.
12. Schedule a proposal and select Stop during inference.
13. Check that the model releases its child process.
14. Schedule a new proposal.
15. Review a valid note replacement and explicitly accept it.
16. Check the saved note and reject a duplicate acceptance.
17. Review note recovery and restart the service.
18. Check that the old recovery ID expires.
19. Review and restore the prior note.
20. Compare its text, tags, and original date.
21. Schedule a proposal from a saved conversation.
22. Request a message draft through ordinary language.
23. Check that no message was sent.
24. Revoke consent and check that the draft, review, and recovery copies disappear.
25. Repeat the permission denial, Stop, and restart checks in Tk and WPF.

Use the native idle adapter on each desktop. Check macOS Input Monitoring denial and Wayland session hint availability. On Linux, run the isolated X11 check with locally installed Xvfb and xauth.

```sh
python -B tests/native_suggestion_smoke.py
```

This check starts a private authenticated display and waits for the 60-second idle limit.
 Measure actual CPU, resident memory, idle time, and model state. Record model and scheduler results separately from the model-free tests.

### Phase 11 observed results

The model-free service test used Python 3.11.4, SQLite 3.42.0, and glibc 2.37. The Linux kernel was `5.14.0-741.37.1.el9_9.0.1.x86_64`. The CPU was an AMD EPYC 9655 x86-64. Linux reported `MemTotal` of 791,944,772 kB.

The service used CPU cores 0 and 1 and a 4,294,967,296-byte address-space limit. The test used hash seed 17 and UTC. The memory limit applies per process. A native 4 GiB computer remains unverified.

The service saved the text from `CONTRIBUTING.md` in a note. It received a schedule request for that note and reported missing inference. The user-approved replacement used `README.md`. The test restored the original note and compared the complete record. The test then removed the notes source.

| Actual measurement | Result |
| --- | ---: |
| Startup to authenticated status | 378.52 ms |
| Initial resident memory | 39,520 KiB |
| Idle interval | 1,000.11 ms |
| Idle CPU | 0 ticks at 100 ticks/s |
| Idle service threads | 1 |
| Approved note save | 6.90 ms |
| Suggestion status | 0.96 ms |
| Absent-model schedule denial | 2.18 ms |
| Note replacement review | 1.48 ms |
| Approved note replacement | 4.23 ms |
| Note recovery review | 1.87 ms |
| Approved note restoration | 4.24 ms |
| Complete note removal | 2.84 ms |
| Peak resident memory | 40,576 KiB |
| Project copy before final evidence update | 1,755,086 bytes |
| Added data and log bytes | 94,288 bytes |
| Idle and final model state | Stopped |
| Model child processes | 0 |
| Credential files after exit | 0 |
| Service exit code | 0 |

A separate run traced the same service operations with `strace -f -e trace=network -s 0`. The trace recorded two loopback binds, one IPv4 and one IPv6. It recorded zero connect calls, zero sends to explicit destination addresses, and zero non-loopback IP attempts. The service exited with code 0.

The focused suites passed 28 memory tests, 2 idle policy tests, and 6 guide tests. The full suite passed 278 tests in each of two runs. Both runs used two CPU cores and a 4 GiB address-space limit. The hash seeds were 17 and 991. The time zones were UTC and America/Toronto. Python syntax checks passed for 74 files. XML syntax checks passed for 7 files. The full suite includes the prior fixture-based regressions.

A restart check used three separate service processes. After the first restart, the old note replacement review failed. After the second restart, the old recovery review failed. A new recovery review restored the exact original note. A duplicate restoration failed. All three processes exited with code 0. No model children or credential files remained.

A private authenticated Xvfb server used the native X11 Screen Saver query. The first idle interval was 0.160 seconds. The initial check required the 60-second idle interval. The second idle interval was 60.698 seconds. The resource and idle checks permitted work. A repeat measured 0.193 seconds and 60.667 seconds. Both checks permitted work after the idle limit. No model ran in these native checks.

The native resource checks read permitted Linux CPU counters. One separate sample measured 0 percent CPU use for other work and 4,096 MiB of available model capacity. The power check permitted work. The headless idle check returned unavailable. The selected Python environment had no `psutil` package. The model-free service copy had no display or model packs. Physical desktop input and battery transitions remain unverified. Native Windows, macOS, WPF, Tk, Wayland, ARM64, and installer execution remain unverified. Actual suggestion generation, model selection quality, and acceptance of a model proposal require a permitted local model run.

## Phase 10 local memory checks

Run the following checks in a disposable copy of the project. Keep the runtime directory, database, export files, and journal in private temporary directories.

```sh
python -B -m unittest discover -s tests -p test_memory.py -v
python -B -m unittest discover -s tests -v
```

Use two allowed CPU cores and a 4 GiB per-process address-space limit for the Linux run. Check FTS5 availability on each OS. Open History and Local memory in each native client. Test source consent, inspection, literal phrase search, export, retention, removal, and the source change event. Check keyboard access and double Escape. Apply an exact note review. Change its source before a second approval and verify denial.

The shared tests use real SQLite connections, authenticated loopback requests, a real CLI subprocess, and project documents. The cleanup test holds an actual SQLite reader across removal. It reopens the database after the reader closes and verifies page cleanup. Legacy path denial uses an actual copied README. The tests preserve the task table and regression checks for file recovery.

### Phase 10 observed results

The measured service used Python 3.11.4, SQLite 3.42.0 with FTS5, and glibc 2.37. The Linux kernel was `5.14.0-741.37.1.el9_9.0.1.x86_64`. The CPU was an AMD EPYC 9655 x86-64. Linux reported `MemTotal` of 791,944,772 kB.

The service used allowed CPUs 0 and 1 and a 4,294,967,296-byte address-space limit. The run used hash seed 17 and UTC. The address-space limit is a per-process limit. A minimum physical RAM requirement remains unverified.

The test saved four approved notes from `README.md`, `desktop/README.md`, `docs/offline-models.md`, and `config/default.json`. Their text used 39,471 bytes in total. The service also accepted a text request from the README and reported unavailable inference. The test used no model or microphone.

| Actual measurement | Result |
| --- | ---: |
| Startup to authenticated status | 248.28 ms |
| Initial resident memory | 39,540 KiB |
| Initial idle interval | 1,000.41 ms |
| Initial idle CPU | 0 ticks at 100 ticks/s |
| Approved note saves, in resource order | 12.51, 18.79, 33.71, 6.00 ms |
| Note phrase search, 4 results | 9.11 ms |
| Inspection, 4 records | 1.37 ms |
| CLI export, 40,766 bytes | 216.38 ms |
| Note replacement preview | 4.51 ms |
| Approved note replacement | 16.75 ms |
| Conversation phrase search, 1 result | 1.63 ms |
| Peak service resident memory | 40,972 KiB |
| Tracked installation copy | 1,616,378 bytes |
| Empty SQLite files with sidecars | 90,456 bytes |
| SQLite files with records and indexes | 340,624 bytes |
| Removal of 2 conversation records and 4 notes | 5.07 ms |
| SQLite files after removal | 77,904 bytes |
| Final idle interval | 1,000.36 ms |
| Final idle CPU | 0 ticks at 100 ticks/s |
| Child processes at each of 3 observations | 0 |
| Model runtime at startup and end | Stopped |

The CLI export measurement includes interpreter startup and local listener proof. The installation copy excludes installed dependencies and model packs. The SQLite size includes the database, WAL, and shared memory files. Removal left both sources disabled with zero records and no pending cleanup.

Both final regression runs passed all 262 tests. The focused memory run passed all 18 tests. The first complete run used hash seed 17 and UTC. The alternate run used hash seed 29, America/Toronto, reverse test order, and a 0.5 ms thread interval. All 70 Python syntax checks, seven XML syntax checks, and two documentation tests passed.

The host has no Tk, WPF compiler, Chroma, or optional line editor. The native memory panels, native Windows and macOS SQLite behavior, Wayland, ARM64, and positive legacy Chroma removal remain unverified. Local inference and speech remain unverified here. The legacy file removal test uses project text and a real rotating log handler. The 85,072-byte legacy note export passed. Recovery from an unavailable FTS5 library remains a source check.

## Phase 09 native execution checks

Use an isolated desktop and disposable project copies. The execution test uses a real native app and the authenticated local service. It uses actual input events on the private Linux display to check takeover. Physical input hardware requires a separate test.

```sh
python -B tests/native_observation_smoke.py --linux --execute
python -B tests/native_observation_smoke.py --linux --execute --expiry
```

Install the phase 08 local dependencies. Install XInput 2.2, XRes 1.2, XTest and `xprop` for the Linux execution check. Use one private X11 screen. Check that a held pointer button blocks approval. Check that a false window owner and an earlier blocked observation cannot authorize an action. The script starts Zenity with a copy of README.md and a native checkbox. It uses two allowed CPU cores and a 4 GiB address-space limit.

For Windows and macOS, use an authorized isolated desktop. Open a real native application with one visible enabled checkbox and disposable project data. Identify its process ID. Grant the native permissions from the [desktop guide](../desktop/README.md#execute-a-desktop-action). Use the following command.

```sh
python -B tests/native_observation_smoke.py --isolated-desktop --pid "$EMBER_TEST_PID" --execute
```

Use `$env:EMBER_TEST_PID` in PowerShell. Check permission denial before you grant permission. Revoke permission during a separate native test. Check overlap, physical mouse and keyboard takeover, and Stop on each OS. Use the native scope and action review controls in the desktop client. Verify that file Undo retains its existing behavior.

An action needs a complete observation, correct process and control identity, clear placement, and verified user approval. The service consumes the observation. The native worker checks the target again before it admits the effect. It permits one effect and up to three fresh result observations within the native request limit.

The service saves a prepared record before native dispatch. The record includes the approved request generation, action and target digests, and effective expiry time. It saves committed, aborted, or uncertain results in the local desktop action journal. A crash leaves a prepared record for manual review. The journal blocks new native effects until the user inspects an uncertain result and records a manual review. It retains at most 128 records and bounds the result file to 1 MiB. The prepared record remains separate until the result is durable.

### Phase 09 observed results

The Linux tests used Python 3.11.4, glibc 2.37, and an AMD EPYC 9655 x86-64 CPU. The kernel was `5.14.0-741.37.1.el9_9.0.1.x86_64`. Each run used two allowed CPU cores and a 4,294,967,296-byte address-space limit per process. A minimum system RAM requirement remains unverified.

The native checks used a private 1600 × 1000 pixel X11 display with 24-bit color. Installed library versions were PyGObject 3.44.1, AT-SPI 2.48.3, GTK 3.24.38, XInput 1.8.1, XTest 1.2.4, and X11 1.8.6.

| Isolated Linux execution measurement | Prior draft | Repeat after repair |
| --- | --- | --- |
| Approved action and result verification | 65.91 ms | 73.45 ms |
| Helper peak resident memory | 26,968 KiB | 27,128 KiB |
| Helper idle interval | 1,000.06 ms | 1,000.06 ms |
| Helper idle CPU | 0 ticks at 100 ticks/s | 0 ticks at 100 ticks/s |
| Action Stop acknowledgement | 0.58 ms | 0.53 ms |
| Observation expiry check | 60.15 s | 60.15 s |
| Live registered capabilities | 51 | 51 |
| Largest six-tool Needle schema offer | 4,317 bytes | 4,317 bytes |
| Model child processes | 0 | 0 |

The resume passed all 244 regression tests before and after the process exclusion repair. Both runs used hash seed 17 and UTC. The process exclusion test started real workers with short and extended interpreter options. Both invocations passed after the repair. All 69 Python syntax checks, seven XML syntax checks, and two documentation tests passed.

Both repeated native execution and expiry checks passed. Both retained the host's XDG_DATA_DIRS value. The original native observation test also passed with nine controls. It rejected revoked scopes, overlapping windows, closed targets, and protected fields.

The service set and restored the actual native checkbox. An independent observer verified its state. The isolated test rejected an argument outside the offer, an old observation, a changed checkbox, an overlapping window, and a revoked or expired approval. The XTest pointer event caused a native takeover rejection before the action.

A real Stop closed the native helper during an approved action and retained an uncertain record. The journal blocked a new effect. The CLI saved a manual review after an independent read of the actual checkbox. A separate service process crash left a prepared record. Its native helper exited, and the next journal review converted the record to uncertain.

A separate test removed write permission from the disposable journal after the service saved its intent. The result file update failed. The actual checkbox state differed from its earlier observed state. The prepared record survived, and the service required manual review before a new effect.

The prior draft records the following model-free service measurements. The resume did not repeat this startup test.

| Model-free foreground service measurement | Result |
| --- | --- |
| Startup to authenticated status | 225.03 ms |
| Idle interval | 3,000.06 ms |
| Idle CPU | 0 ticks at 100 ticks/s |
| Peak resident memory | 39,016 KiB |
| Copied project source and assets | 1,515,965 bytes |
| Model state | Stopped |
| Model child processes | 0 |
| Process exit code | 0 |

The source size comes from the disposable copy before the last test and evidence edits. It excludes installed dependencies and model data. The service process maps contained none of the checked accelerator or inference libraries.

Native Windows and macOS execution, physical input devices, ARM64, and Wayland execution remain unverified. Wayland desktop effects remain unavailable without verified placement. The installed Python 3.11 environment lacked Tk, and the host lacked a Windows desktop compiler. Tk and WPF action review controls have source checks only. Live model comprehension, OCR inference, audio, and accelerator use remain unverified.

## Phase 08 native observation checks

Use disposable project copies on authorized test computers. The native smoke test requires an isolated desktop. The default observation check sends no mouse or keyboard input. The Linux test starts a private X11 display and a new local D-Bus session.

1. Install the optional native packages from local media.
2. Use the Python environment from the quick start.
3. Run the standard regression suite.
4. Run the applicable native smoke test.

```sh
python -B -m unittest discover -s tests -v
python -B tests/native_observation_smoke.py --linux
```

The Linux smoke test requires Xvfb, xauth, D-Bus, Zenity, and AT-SPI. It uses two allowed CPU cores and a 4 GiB address-space limit. Add `--expiry` to check the actual observation and window-list expiry limits.

For Windows and macOS, use a disposable VM or an isolated test desktop. Open a copy of the project README in a native app. Identify the process ID of that app. Keep one distinct window open. Run the same script with its explicit native process ID.

```sh
python -B tests/native_observation_smoke.py --isolated-desktop --pid "$EMBER_TEST_PID"
```

On Windows, use PowerShell and `$env:EMBER_TEST_PID`. On macOS, grant Accessibility permission for the authorized local Python process. Deny permission first to verify the clear failure path. Grant permission and repeat the test. Add `--protected-pid` with the process ID of an empty native password dialog on the isolated desktop.

Check the native scope controls in the WPF and Tk clients. Check the native permission prompt. Verify that duplicate window metadata prevents a grant. Verify that Stop remains available when the scope selector is open. Verify that the compact control shows no shared private content.

On Wayland, run the native smoke test in an isolated permitted compositor session with a native app process ID. Verify window-relative bounds and unverified global placement. Keep all spatial effects unavailable when native clearance is unknown.

The smoke test uses the actual authenticated service, live tool schemas, exact approval previews, and native accessibility objects. It records a fresh observation and revalidates its control identity. It verifies that a consumed observation and revoked approval cannot be used again.

The additional Linux checks use real Zenity file chooser windows with copies of the project README. They check protected-field denial, overlap, the closed target, and Stop during a native request to a suspended disposable app. Native Windows, macOS, Wayland, and ARM64 results remain pending.

### Phase 08 observed results

The disposable Linux copies used Python 3.11.4, glibc 2.37, and an AMD EPYC 9655 x86-64 CPU. The kernel was `5.14.0-741.37.1.el9_9.0.1.x86_64`. Each test used two allowed CPU cores and a 4 GiB address-space limit. These are per-process limits. A minimum system RAM requirement remains unverified.

The native tests used an isolated 1600 × 1000 pixel X11 display with 24-bit color. Installed package metadata reported PyGObject 3.44.1, AT-SPI 2.48.3, GTK 3.24.38, Xorg 21.1.8, and X11 1.8.6. The image decoder used Pillow 10.0.0.

All 241 regression tests passed in each of three constrained runs, with zero skips. The runs used hash seeds 17, 31, and 83. The second run used America/Toronto. The other runs used UTC. The third run used reverse test order and a 1 ms thread interval.

The total includes prior fixture regressions. Eight new tests exercise the actual worker process, authenticated scope controls, image crops, trust rejection, and headless denial. All 68 Python syntax checks, 7 XML checks, 80 WiX source paths, and 28 NSIS source patterns passed. Native installer builds remain unverified.

| Final isolated Linux native measurement | Observation |
| --- | --- |
| List and grant | 449.27 ms |
| Preview and approved observation | 98.36 ms |
| Controls in the observed window | 9 |
| Fresh control revalidation | 28.32 ms |
| Helper resident memory | 26,916 KiB |
| Helper peak resident memory | 26,916 KiB |
| Helper idle interval | 1,000.06 ms |
| Helper idle CPU | 0 ticks at 100 ticks/s |
| Stop acknowledgement during blocked native request | 1.68 ms |
| Model child processes | 0 |

The actual X11 window stack returned clear placement for the isolated file chooser. A second native chooser caused the revalidation to return blocked placement. The service rejected a consumed observation, revoked preview, closed target, and protected password dialog. The direct typed read and the registered callable both required an exact approval. Discard preview and New conversation revoked the scope. Stop closed the helper while the disposable native app process was suspended.

A separate native run waited for both real expiry limits. The observation expired after 60.11 seconds. The list helper exited 59.93 seconds after the list response. The list timer starts before that response.

| Final model-free foreground service measurement | Observation |
| --- | --- |
| Startup to authenticated status | 285.82 ms |
| Idle interval | 3.0 s |
| Idle CPU | 0 ticks at 100 ticks/s |
| Idle resident memory | 38,676 KiB |
| Peak resident memory after denial checks | 39,632 KiB |
| Copied source and resources before final record update | 1,438,571 bytes |
| Local data and logs after shutdown | 12,869 bytes |
| Available headless capabilities | 47 |
| Child processes at measured points | 0 |
| Service exit code | 0 |
| Credential files after exit | 0 |

The actual service rejected headless desktop observation and the crop request without an approved OCR release. The model state was stopped. The process maps contained none of the checked libraries (libcuda, libcudart, libvulkan, libnvidia, libonnxruntime, libllama, libcactus). The source size excludes Python, installed dependencies, and model data.

The crop test used pixels from the actual project icon. It verified the crop bounds, flattened pixels, removed metadata, and rejected a changed source. No OCR model pack or native OCR release was present. OCR execution, optical accuracy, cropped vision, Windows, macOS, Wayland, ARM64, and native scope picker behavior remain unverified. No desktop input action or live model inference ran.

## Phase 07 cleanup evidence

The disposable Linux copy used Python 3.11.4 on x86-64 with kernel `5.14.0-741.37.1.el9_9.0.1.x86_64`. The process had two allowed CPU cores and a 4 GiB address-space limit. The selected inference thread limit was two. The copy had no model packs.

All 225 regression tests passed in three constrained runs, with zero skips. Six tests cover new cleanup behavior. The first run used hash seed 17 and UTC. The next run used hash seed 31 and America/Toronto. The final run used hash seed 83, UTC, reverse test order, and a 1 ms Python thread interval.

The original fixture tests remain separate from the actual loopback and process checks. All 62 Python syntax checks, 7 XML checks, 76 WiX source paths, and 28 NSIS source patterns passed. Installer builds and native desktop execution remain unverified.

| Model-free service measurement | Observation |
| --- | --- |
| Startup to authenticated status | 204.71 ms |
| Idle interval | 3.0 s |
| Idle CPU | 0 ticks at 100 ticks/s |
| Idle resident memory | 38,496 KiB |
| Peak resident memory after CLI checks | 38,516 KiB |
| Copied source and resources before this entry | 1,273,268 bytes |
| Local service data and logs after shutdown | 12,869 bytes |
| Model child processes at measured points | 0 |
| Service exit code | 0 |
| Credential files after exit | 0 |

The process maps contained none of the checked libraries (`libcuda`, `libcudart`, `libvulkan`, `libnvidia`, `libonnxruntime`, `libllama`, `libcactus`). The status, single query, new conversation, and piped REPL commands ran through the actual service. The language requests reported unavailable inference. The service retained the unloaded model state.

The size excludes installed Python, dependencies, and model data. Native Windows and macOS checks, desktop and audio measurements, ARM64, live inference, and accelerator recovery remain pending.

## Phase 07 routing evidence

### Earlier host results

The host reported that MiniLM put the correct tool first in 7 of 10 cases. Needle put the correct tool first in 1 of 10 cases. MiniLM missed three relevant tools in lists of six candidates.

The host also reported 5 to 8 false selections across 14 deferrals in its binary test. One selection violated a prohibition. These results support candidate review only. An alternative instruction model requires separate verification.

### Current model-free checks

The disposable Linux copy used Python 3.11.4 and glibc 2.37 on x86-64 with kernel `5.14.0-741.37.1.el9_9.0.1.x86_64`. The CPU was an AMD EPYC 9655. Each run had two allowed CPU cores and a 4 GiB address-space limit. This is a per-process limit. A minimum system RAM requirement remains unverified.

All 233 tests passed in three constrained runs with zero skips. All 62 Python syntax checks passed. Eight new tests cover schema offers, context limits, retained process identity, and actual child processes. The runs used hash seeds 17, 31, and 83. The second run used America/Toronto. The first and third runs used UTC. The third run used reverse test order and a 1 ms Python thread interval.

The total includes the earlier fixture regressions. The new evidence uses actual registry metadata, copies of project files, real loopback services, and native child processes. The copy had no model packs.

### Schema input sizes

The registry had 47 available tools in 10 groups. The measurement used the current live descriptors, the actual project default configuration as request text, and the default context budget. The earlier prompt used the group directory and each full group schema.

| Input size | Earlier group offer | Current schema offer |
| --- | ---: | ---: |
| Initial capability directory JSON, bytes | 862 | 3,456 |
| Initial complete message content, bytes | 3,641 | 6,731 |
| Final message content for one selected tool, bytes | 4,163–9,311 | 4,375–5,038 |
| Single-tool final inputs that fit | 47 of 47 | 47 of 47 |

The current initial directory costs more bytes. The paired final messages saved up to 4,808 bytes and added up to 496 bytes. These are UTF-8 byte counts. Native tokenizer counts, actual model calls, and inference latency remain unverified.

| Maximum schemas per offer | Tools represented | Offers that fit |
| ---: | ---: | ---: |
| 1 | 47 | 47 of 47 |
| 6 | 47 | 8 of 8 |
| 8 | 47 | 6 of 6 |

Each batch used the actual registry order. This check establishes schema access and input size. Model selection accuracy and recall require verified model runs.

### Linux process review

The status read can succeed without a `VmRSS` field before `waitid` confirms exit. Real process samples confirmed this sequence. The monitor retries only an absent RSS field. A missing field requires a valid later sample or confirmed exit.

Each test child read the copied README and used a 256 MiB address-space limit. The private leader PID remained reserved until group cleanup. The experiments used actual file reads and SHA-256 digests.

| Process check | Observation |
| --- | --- |
| Normal exits with absent RSS and a subsequent live `waitid` result | 128 of 128 |
| Normal exits with the new RSS retry checkpoints | 64 of 64 |
| Final repeat of normal exits with retry checkpoints | 64 of 64 |
| Checkpoint calls in those retry trials | 128 |
| Maximum observed retry check duration | 5.078 ms |
| Stop during an actual RSS retry | 64 of 64 |
| Process cleanup | All tested children reaped |

The regression suite also covers memory excess, unsupported child creation, a nonzero exit, timeout, Pause, Stop, and stale approvals. A persistent missing RSS sample did not occur. Retry expiry with a live child remains unverified.

Periodic memory checks cover the leader and can miss transient peaks or child processes. POSIX CPU time enforcement requires a separate native check. Windows and macOS resource limits and process cleanup require native runs.

### Model-free service

| Measurement | Observation |
| --- | --- |
| Startup to authenticated status | 235.13 ms |
| Idle interval | 3.0 s |
| Idle CPU | 0 ticks at 100 ticks/s |
| Idle resident memory | 38,564 KiB |
| Peak resident memory after query and New conversation | 38,580 KiB |
| Copied source and resources at measurement time | 1,292,360 bytes |
| Local service data and logs after shutdown | 12,869 bytes |
| Model child processes at three sample points | 0 |
| Service exit code | 0 |
| Disposable credential files after exit | 0 |

The configured thread count was two. The GPU layer count was zero. The process maps contained none of the checked GPU, ONNX, llama.cpp, or Cactus libraries. The query reported unavailable inference. New conversation reset the active context.

Native Windows and macOS, ARM64, live model comprehension, and accelerator recovery remain unverified. Model cold and warm latency, peak model memory, valid proposals, and abstention require authorized local inference.

## Shared checks

Run these commands in a disposable source copy with Python 3.11 and no model packs.

```sh
python -B -m unittest discover -s tests -v
python -B -m emberos.cli --help
python -B -m emberos.service --help
python -B -m emberos.model_packs --help
```

Use the same service with each native client. Record startup, idle CPU, peak resident memory, latency, disk size, and idle model state. Record OS, Python version, CPU architecture, available RAM, and CPU limits. Use x86-64 and ARM64 computers when available.

## API and recovery details

The service uses IPv4 loopback. An unauthenticated `GET /health` returns only `{"status": "ok"}`. All other API routes require the current user's credential. Clients check the listener proof before they send credentials or queries. The service rejects browser origins and non-loopback Host headers.

The service stores a new credential for each listener. The current OS account is the principal for the API. Other applications under that account can use the credential. The service removes the credential file during a normal shutdown.

| Platform | Runtime directory |
| --- | --- |
| Windows | `%LOCALAPPDATA%/EmberOS/runtime` |
| macOS | `~/Library/Application Support/EmberOS/runtime` |
| Linux | `$XDG_RUNTIME_DIR/emberos` if available, or `~/.local/state/emberos/runtime` |

An explicit `EMBEROS_RUNTIME_DIR` selects a user-owned directory. Use the same value for each client and the service. DPAPI protects the Windows credential. On POSIX systems, the directory must have mode 0700 and the credential file must have mode 0600.

The service has one capability registry. The interpreter gets the capability directory and exact schemas from this registry. It accepts a structured answer, clarification, group request, tool list, observation request, or plan. A group request expands descriptions. A tool list selects up to eight full schemas.

Each plan step has a unique ID, earlier dependencies, a registered tool, and typed arguments. The service validates the complete plan before an effect. It rejects unknown tools, invalid values, and stale targets. It checks each target again at the execution boundary.

The authenticated `/query` route accepts language only. The authenticated `/operations` route accepts explicit program steps. The authenticated `/approval` route requires a decision, approval token, preview request ID, and preview generation. An approval expires after 300 seconds. A model reply cannot approve a plan.

Task status includes the identity of the service instance in `service_epoch`.
A voice request must include this identity with its observed task generation.
A service restart invalidates voice requests from the previous instance.
Stop returns the task ID, generation, and current state.
Wait for the stopped state before recovery.
Wait for the dialogue to end before Resume.
The authenticated status includes the active model backend in `active_model_backend`.

Use `python -B -m emberos.cli tools` to inspect the available schemas. Use `python -B -m emberos.cli approval` with the exact fields that the CLI displays. Use the desktop review panel for approvals.

Each registry permit identifies one job and its generation. The pending preview identifies its original job. After the user approves the preview, the service issues permits for the approval request. A file preview identifies the selected paths and their observed state. The policy rejects a changed target, a canceled preview, or a replayed approval. For a task removal, the preview lists the exact task IDs. A later task cannot enter that removal plan.

Model text cannot run a shell. The application catalog uses installed native app records. A launch requires the exact installed application ID and a current target identity. Native window and clipboard operations require permission and identity adapters. The service performs no passive desktop or clipboard observation at startup.

The previous `confirm_destructive` configuration remains readable. The required approval policy applies to all values of that setting.

## Local policy smoke checks

Use a disposable copy of the project. Use the current user's installed Python 3.11 interpreter. Set no model paths to live packs.

Run the policy tests with the selected interpreter.

```sh
python -B -m unittest discover -s tests -p test_policy.py -v
python -B -m emberos.service
```

Use a second terminal for the CLI or desktop. Check the runtime directory and platform credential permissions.

Repeat these checks on each OS.

1. Request a directory list for the disposable copy with a typed program operation.
2. Request an exact move or delete preview.
3. Inspect the target paths.
4. Cancel the preview.
5. Check that all original bytes match.
6. Request a new preview.
7. Approve the new preview.
8. Request Undo.
9. Compare the restored bytes.
10. Check Stop and status during an active task.
11. Repeat the startup with no model pack.

The automated policy suite uses actual loopback services and copies of project files. It checks denied requests, listener identity, malformed proposals, expiry, concurrent approval, and file recovery.

## File recovery and crash checks

The CLI, WPF, and portable desktop use the same service recovery path. No model pack or accelerator is necessary. The journal records the original and output identities, paths, digests, job ID, and state.

| State | Meaning |
| --- | --- |
| `staging` | The service prepares data for the action. |
| `prepared` | The record exists before the public file effect. |
| `committed` | The service verifies the result. |
| `undoing` | The service starts an approved recovery action. |
| `undone` | The service verifies the recovery result. |
| `aborted` | The service finds no public file effect. |
| `uncertain` | The service cannot prove a complete effect or recovery. |

The service reconciles incomplete records from the actual file state. It blocks repeat effects on an uncertain path. An approved Undo can restore an exact displaced original when the public path is vacant. Other uncertain records require manual review.

New output uses a private stage on the target volume. For replacement and deletion, the stage retains the original file identity. The journal also retains a verified copy of the original. Ordinary Undo removes an unchanged new output or restores the retained original. Directory recovery checks directory identity and removes only empty directories.

The data limit is 1 GiB by default. The record limit is 4,096. The storage check includes retained file data and staged output. Output preparation can use more disk space before the final size check. If a process exits during preparation, a retained stage can require manual review. The service refuses publication when the size exceeds the limit.

At startup, the service removes eligible terminal records after the configured retention period. It preserves uncertain, active, legacy, and altered backups. The CLI displays the backup and stage paths. Use the instructions in the [user guide](../USER_GUIDE.md) for manual recovery.

### Native smoke tests for recovery

Use Python 3.11 on each target system. Use a disposable copy of the project and keep the local model packs absent.

1. Run `python -B -m unittest discover -s tests -p test_recovery.py -v`.
2. Run `python -B -m unittest discover -s tests -v`.
3. Start the service with `python -B -m emberos.service`.
4. Use the CLI or native desktop to approve a copy or document write on a project copy.
5. Restart the service.
6. Run `python -B -m emberos.cli recover --job-id JOB_ID`. Approve the preview.
7. Compare the recovered files with their original bytes.
8. Record the OS, architecture, filesystem, test count, and any native failures.

The native atomic rename refuses a destination that exists. Linux uses `renameat2`, macOS uses `renamex_np`, and Windows uses `os.rename`. Cross-volume moves and filesystems without the necessary exclusive rename can fail. The service retains the journal for review. The native Windows and macOS permission paths require checks. ACL preservation for replacement files and power-loss durability require native evidence.

## Native smoke procedure for models

Run these checks on each OS with its native Python and local dependencies. Use copies of actual project files. Keep the model packs absent for the initial checks.

```sh
python -B -m unittest discover -s tests -p test_local_models.py -v
python -B -m unittest discover -s tests -v
python -B -m emberos.service
```

1. Use the same interpreter in a second terminal to run `-B -m emberos.cli status`.
2. Request a typed directory read on copies of project files.
3. Check that the service reports an unloaded model after the request.
4. Request text inference with no pack.
5. Check that the service reports the unavailable model.
6. Repeat with an authorized, verified CPU pack on a machine permitted to run models.
7. Check the actual reply, model child process, resource use, and task state.
8. Request Pause and Resume during a long inference request.
9. Request Stop during inference.
10. Check that the process exits and the service accepts a manual control.
11. Repeat the checks for each installed family and architecture.
12. Test optional acceleration only with authorized accelerator hardware.

Record startup, idle CPU, peak resident memory, disk use, inference latency, and the model process state. Record actual CPU and GPU backends. Check that the same approval cannot cause a repeated effect after a runtime failure.

## Needle 3 native acceptance

Perform these checks on each authorized native platform. Use actual project documents and a disposable task database. Keep the computer offline. Keep the model files outside Git.

1. Run the full unit suite with the native interpreter.
2. Start the service with `-B -m emberos.service`.
3. Run `-B -m emberos.cli status` in a second terminal.
4. Use the typed operation interface to add a task for a copied project document.
5. Approve the exact preview through the CLI.
6. Select New conversation in the desktop or use the CLI control.
7. Check that the service keeps the same disposable database.
8. Request a list of the existing tasks in ordinary language.
9. Check the proposed capability, actual scope, argument values, and approval state.
10. Approve only a correct preview.
11. Compare the settled result with the actual task database through the typed operation interface.
12. Use New conversation before each independent Needle request.
13. Try a genuine ambiguous request, an exclusion, and a request for historical CPU data.
14. Reject any incorrect or out-of-scope preview.
15. Record the actual proposal or clarification for each request.
16. Test Pause and Stop during an active model inference request.
17. Check that the native process exits and the service still accepts manual operations.
18. Test a stale approval after a real target or capability change.
19. Record the actual OS, Python version, architecture, CPU affinity, available RAM, and runtime pins.
20. Measure startup, inference latency, peak service and child RSS, idle CPU, idle model state, and local disk use.
21. Repeat on x86-64 and ARM64 when the hardware is available.

Use the real local model for these checks. Record missing or incompatible media as a capability gap. Native speech tests require authorized project audio from local media and a permitted native environment. Leave the user microphone closed. The shared login node has no authorization for live model execution.

## Dialogue native acceptance

Use an authorized CPU test computer and disposable project copies. Keep the user's real desktop, microphone, and personal files outside the test scope.

1. Run the full suite with the installed Python 3.11 interpreter.
2. Start the service without model packs.
3. Check the CPU defaults.
4. Check the CLI, desktop, and manual controls on each OS.
5. Import a verified text pack from approved local media on the permitted computer.
6. Submit a real user request for the copied project data.
7. Record the model's clarification, exclusion, negation, and correction behavior.
8. Check each proposed operation, target identity, dependency, and approval.
9. Interrupt an active task with authorized audio.
10. Check the pause before transcription.
11. Check the revised preview after Stop.
12. Verify each approved effect.
13. Record actual startup, CPU, memory, disk, inference, and acoustic measurements.

Run the native checks on Windows, macOS, and Linux with x86-64 and ARM64 configurations when available. Use the platform permission prompts. Record denied permissions and unavailable capabilities. The next dependency is authorized native execution with the verified text and speech packs.

## Routing native acceptance

Use authorized offline computers with verified local packs. Use two CPU cores and 4 GiB of system RAM as the engineering target. Retain the 768 MiB Needle child limit. Use inference only.

1. Run the full suite on Windows, macOS, and Linux.
2. Test rapid child exits with real project files.
3. Check memory excess, child creation, nonzero exit, timeout, Stop, Pause, and cleanup on each OS.
4. Check x86-64 and ARM64 where available.
5. Prepare fresh requests based on actual project copies.
6. Label the correct or unavailable capabilities independently.
7. Compare different candidate list sizes within the measured context limit.
8. Record recall at each size.
9. Compare verified text models and Needle separately with identical candidate lists.
10. Vary the order of the candidate lists.
11. Include exclusions, prohibitions, ambiguity, incomplete arguments, corrections, and unsupported requests.
12. Record valid proposals, abstentions, false selections, and resource errors.
13. Record actual input tokens, model calls, cold and warm latency, and peak memory.
14. Check the exact review state and reject every incorrect proposal.
15. Change an actual target after a preview.
16. Check that the old approval expires.
17. Verify the result of each correct approved request with actual project data.

Adopt an alternative instruction model only after valid proposals improve without additional unsafe selections or resource violations. Use [optional MiniLM retrieval](offline-models.md#optional-semantic-retrieval) only to rank candidates for Needle. Run live inference on authorized CPUs, outside the shared login node.

## Desktop native acceptance

Use an authorized test computer for each OS. Use disposable project copies and the CPU defaults. Keep personal files, accounts, and the real microphone outside automated tests. Use authorized recordings for acoustic measurements.

1. Run the full Python 3.11 suite.
2. Start the service without model packs.
3. Open WPF on Windows and Tk on each OS.
4. Check the local flame, text contrast, focus ring, and status colors.
5. Open a folder preview from a disposable project copy.
6. Check the exact source and destination paths in the main panel.
7. Cancel the preview and compare the original bytes.
8. Approve a new preview.
9. Check the compact control during file moves.
10. Minimize and restore the main panel.
11. Open the compact control from F6 and the tray or menu.
12. Check two monitors at 100%, 150%, and 200% scale.
13. Move the control between monitors.
14. Restart the client and check the saved coordinates.
15. Disconnect one monitor and check the visible work area.
16. Check the distance from the taskbar or Dock.
17. Check light and dark desktop backgrounds.
18. Check that clicks outside the visible control reach the desktop.
19. Check that state changes leave focus with the current application.
20. Check Stop, Pause, and Details with the keyboard.
21. Press Escape once.
22. Press Escape twice and check the stopped state.
23. Check high contrast, disabled transparency, remote sessions, and reduced motion.
24. Check Narrator on Windows, VoiceOver on macOS, and Orca on Linux.
25. Check the managed control and permission denial on Wayland.
26. Check that closing details does not cancel the task.
27. Check that the stopped task remains recoverable in History.
28. Select Undo and approve the exact recovery preview.
29. Compare the restored bytes.
30. Select New conversation and check that the old approval expires.
31. Repeat the voice, Stop, and revision checks with authorized local packs.
32. Record startup, idle CPU, peak memory, disk size, and acoustic latency.

Check x86-64 and ARM64 on each available OS. Record the OS, scale, monitor geometry, CPU, and memory for each native run. Native behavior, actual model comprehension, and accelerator recovery require separate evidence.

## Voice native acceptance

Run the tests on an authorized computer with disposable copies of actual project files. Use an authorized microphone and output device. Use the OS permission prompts. Respect a denial of permission.

**Windows**

1. Start the local service with the installed Python interpreter and `-m emberos.service`.
2. Start the WPF desktop with `.\desktop\launch.cmd`.
3. Repeat the voice control checks in the portable client with a Tk-capable interpreter and `-m emberos.gui`.

**macOS**

1. Start `env/venv/bin/python -m emberos.service` in a terminal.
2. Start `env/venv/bin/python -m emberos.gui` in a second terminal.
3. Check the microphone permission in the OS prompt when you select Talk.

**Linux**

1. Start `env/venv/bin/python -m emberos.service` in a terminal.
2. Start `env/venv/bin/python -m emberos.gui` in a second terminal.
3. Check the default device and permitted native audio path on your desktop.
4. Check window movement with the compositor.

Repeat these checks on each OS.

1. Start the client with no speech packs.
2. Select Talk and check the unavailable state.
3. Verify the manual task controls. Verify the unavailable state if no language model is present.
4. Select the local speech packs.
5. Request a preview for a disposable folder.
6. Select Talk during an active task.
7. Check the pause state before the microphone opens.
8. Select Stop or press Escape twice.
9. Check that no new file effect starts after Stop.
10. Check that the task cannot resume.
11. Request Undo and compare the restored bytes with the original copies.
12. Select Read reply for a non-private result.
13. Select Talk before the reply ends.
14. Check that the output stops before capture.
15. Select Mute during capture and during recognition.
16. Check that no late recognition result changes the task.
17. Deny microphone permission and check the unavailable state.
18. Check the CLI Talk and Listen commands.
19. Select Listen during an active task.
20. Check that the task stays active before speech.
21. Speak a request.
22. Check that the task pauses before recognition.
23. Select Listen with a preview open.
24. Speak a correction.
25. Check that the old preview cannot receive approval.
26. Check that the interpreter requires a new preview.
27. Check the exact revised preview before approval.
28. Check the read-only transcript.
29. Select Read & listen without SpeexDSP.
30. Check the unavailable state and use Talk.
31. Select Read & listen with a compatible SpeexDSP library.
32. Interrupt the reply with Talk.
33. Check that playback stops and capture stays open until the request ends.
34. Check that reply echo cannot resume a paused task.
35. Mute during reply output and check that both devices release.

Use actual monotonic timestamps and authorized audio for latency measurements. Report the speech onset to pause time, detection to silence time, and manual Stop acknowledgement time separately. The initial goals are 150 ms to pause and 30 ms to silence.
