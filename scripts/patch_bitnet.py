"""Add a static-link option to exactly one recognized BitNet CMake configure command."""
import ast
import sys
from pathlib import Path


def configure(source):
    commands = []
    for call in ast.walk(ast.parse(source)):
        if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
                and call.func.id == "run_command" and call.args and isinstance(call.args[0], ast.List)):
            continue
        args = call.args[0].elts
        literals = [getattr(node, "value", None) for node in args]
        if literals[:3] == ["cmake", "-B", "build"]:
            commands.append((args[2], [v for v in literals if isinstance(v, str)
                                       and v.startswith("-DBUILD_SHARED_LIBS")]))
    if len(commands) != 1:
        raise ValueError("Unexpected configure command in BitNet setup_env.py; inspect before building")
    end, flags = commands[0]
    if flags == ["-DBUILD_SHARED_LIBS=OFF"]:
        return source
    if flags:
        raise ValueError("Conflicting BUILD_SHARED_LIBS option in BitNet setup_env.py")
    data = source.encode("utf8")
    pos = sum(map(len, data.splitlines(True)[:end.end_lineno - 1])) + end.end_col_offset
    return (data[:pos] + b', "-DBUILD_SHARED_LIBS=OFF"' + data[pos:]).decode("utf8")


if __name__ == "__main__":
    path = Path(sys.argv[1])
    original = path.read_bytes().decode("utf8")
    updated = configure(original)
    if updated != original:
        path.write_bytes(updated.encode("utf8"))
