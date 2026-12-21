"""Require a CPU build in the recognized BitNet CMake configure command."""
import ast
import sys
from pathlib import Path

CPU_OPTIONS = ("GGML_CUDA", "LLAMA_CUBLAS", "GGML_HIP", "GGML_METAL", "LLAMA_METAL",
               "GGML_VULKAN", "GGML_SYCL", "GGML_OPENCL", "GGML_RPC")


def configure(source):
    commands = []
    for call in ast.walk(ast.parse(source)):
        if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
                and call.func.id == "run_command" and call.args and isinstance(call.args[0], ast.List)):
            continue
        args = call.args[0].elts
        literals = [getattr(node, "value", None) for node in args]
        if literals[:3] == ["cmake", "-B", "build"]:
            commands.append((args[2], args[-1], [v for v in literals if isinstance(v, str)]))
    if len(commands) != 1:
        raise ValueError("Unexpected configure command in BitNet setup_env.py; inspect before building")
    end, last, literals = commands[0]
    flags = [v for v in literals if v.startswith("-DBUILD_SHARED_LIBS")]
    if flags and flags != ["-DBUILD_SHARED_LIBS=OFF"]:
        raise ValueError("Conflicting BUILD_SHARED_LIBS option in BitNet setup_env.py")
    cpu_flags = []
    for option in CPU_OPTIONS:
        prefix = f"-D{option}="
        existing = [value for value in literals if value.startswith(prefix)]
        if existing and existing != [prefix + "OFF"]:
            raise ValueError(f"Conflicting {option} option in BitNet setup_env.py")
        if not existing:
            cpu_flags.append(prefix + "OFF")

    data = source.encode("utf8")
    lines = data.splitlines(True)

    def offset(node):
        return sum(map(len, lines[:node.end_lineno - 1])) + node.end_col_offset

    # Append the CPU flags after any expanded upstream argument list.
    pos = offset(last)
    suffix = "".join(f', "{flag}"' for flag in cpu_flags).encode("utf8")
    data = data[:pos] + suffix + data[pos:]
    if not flags:
        pos = offset(end)
        data = data[:pos] + b', "-DBUILD_SHARED_LIBS=OFF"' + data[pos:]
    return data.decode("utf8")


if __name__ == "__main__":
    path = Path(sys.argv[1])
    original = path.read_bytes().decode("utf8")
    updated = configure(original)
    if updated != original:
        path.write_bytes(updated.encode("utf8"))
