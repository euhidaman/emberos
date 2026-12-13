# Windows prototype review · 13 December 2026

The prototype runs locally on a CPU-only Windows laptop. The main demo groups files by type, shows each planned move, asks for approval, and supports Undo.

| Area | Evidence | Remaining work |
| --- | --- | --- |
| Desktop chat | On Windows, the user built and launched the WPF client with the built-in .NET Framework 4.8 C# compiler and queried available RAM. The tested build required no .NET SDK. | Recheck text entry and sending a prompt on the latest build. The reported input issue is still open. |
| File organization | On Windows, Cancel left 11 files untouched. Confirm moved them by type, including PPTX into Presentations. Undo restored all 11 and removed the category folders created by the operation. | Verify on Windows that a pre-existing Images folder survives Undo. Check long paths and the folder picker. |
| File operations | The code validates the saved move list, journals moves for Undo, checks archive entries before extraction, and hashes duplicate candidates in blocks. Automated tests cover conflicts and recovery scenarios. | Extend Windows coverage for conflicts and recovery across additional file operations. |
| Desktop and Start shortcuts | The revised launcher checks for a listener after a connection timeout and starts the backend with embedded Python. The C# host manages shortcuts. | Build the revised host with Windows csc.exe and verify icon launch, one backend, chat input, error reporting, and shortcut removal. |
| Setup and performance | CPU-only inference worked on the test laptop using its existing llama-server binary. | Verify a fresh rebuild, disk and installer checks, pip repair, static linking, and measure startup time, response latency and RAM. |

The user reported 20 passing Python tests on Windows for the December 10 package. The revised suite subsequently passed 32 tests on Linux. The latest launcher still needs an end-to-end Windows run.

The broader design still needs authenticated local communication, consistent permissions across tools, and CPU and memory limits. The Windows runtime uses BitNet. The experimental SmolLM2 planner is separate.

See [Windows verification](WINDOWS-VERIFY.md) for commands and [prototype audit](PROTOTYPE-AUDIT.md) for the architecture and comparison with the mentor's guide.
