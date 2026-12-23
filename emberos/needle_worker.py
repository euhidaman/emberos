"""Private Cactus CPU worker. The parent supplies no application handles."""
import ctypes as c
import hashlib
import json
import math
import os
from pathlib import Path
import stat
import sys
import threading


def identity(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns,
            info.st_ctime_ns, info.st_mode, info.st_nlink)


def open_verified(path, flags):
    if os.name != "nt":
        return os.fdopen(os.open(path, flags), "rb")
    # Refuse write and delete sharing until the DLL load or weight read ends.
    import msvcrt
    from ctypes import wintypes
    kernel = c.WinDLL("kernel32", use_last_error=True, winmode=0x00000800)
    create = kernel.CreateFileW
    create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, c.c_void_p,
                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    create.restype = wintypes.HANDLE
    handle = create(str(path), 0x80000000, 1, None, 3, 0x00200080, None)
    if handle == c.c_void_p(-1).value:
        raise OSError("Cannot lock the private Cactus file.")
    try:
        descriptor = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.CloseHandle(handle)
        raise
    return os.fdopen(descriptor, "rb")


def verified_file(spec):
    """Hold the open file through the native load and verify the named identity."""
    path = Path(spec["name"])
    if path.name != str(path):
        raise ValueError("Invalid file name.")
    before = path.lstat()
    if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1
            or before.st_mode & 0o222 or before.st_size != spec["bytes"]
            or getattr(before, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError("Invalid private file.")
    flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
             | getattr(os, "O_NONBLOCK", 0))
    stream = open_verified(path, flags)
    try:
        if identity(os.fstat(stream.fileno())) != identity(before):
            raise ValueError("File changed.")
        data = stream.read(spec["bytes"] + 1)
        if (len(data) != spec["bytes"] or hashlib.sha256(data).hexdigest() != spec["sha256"]
                or identity(os.fstat(stream.fileno())) != identity(before)
                or identity(path.lstat()) != identity(before)):
            raise ValueError("File verification failed.")
        return stream, data
    except BaseException:
        stream.close()
        raise


def retrieval_text(tool):
    """Use the description alone when it defines the entire action."""
    description = tool["description"]
    if not tool["parameters"]["properties"] and description.strip():
        return description
    return tool["name"].replace("_", " ") + " " + description


def rank(engine, request):
    def vector(text):
        raw = text.encode()
        size = engine.cactus_embed(raw, None, 0, None, 0)
        if not 0 < size <= 16384:
            raise ValueError("Invalid vector size.")
        data = (c.c_float * size)()
        if engine.cactus_embed(raw, None, 0, data, size) < 0:
            raise ValueError("Cannot compute the local vector.")
        scale = math.hypot(*data)
        if not math.isfinite(scale) or not scale:
            raise ValueError("Invalid local vector.")
        return [v / scale for v in data]

    query = vector(request["text"])

    def similarity(tool):
        features = vector(retrieval_text(tool))
        if len(features) != len(query):
            raise ValueError("Unexpected vector size.")
        return math.fsum(a * b for a, b in zip(features, query))

    return sorted(request["tools"], key=similarity, reverse=True)[:request["limit"]]


class EmbeddingInputLimit(ValueError):
    pass


def semantic_rank(request):
    spec = request["embedding"]
    sys.path.extend(spec["package_dirs"])
    import numpy as np
    import onnxruntime as ort
    from tokenizers import Tokenizer

    ort.disable_telemetry_events()
    options = ort.SessionOptions()
    options.intra_op_num_threads = request["threads"]
    options.inter_op_num_threads = 1
    model, weights = verified_file(spec["files"][0])
    with model:
        # Open the verified bytes without a path to external tensor data.
        session = ort.InferenceSession(weights, sess_options=options,
                                       providers=["CPUExecutionProvider"])
    del weights
    session.disable_fallback()
    if session.get_providers() != ["CPUExecutionProvider"]:
        raise ValueError("Invalid semantic retrieval provider.")
    tokenizer, data = verified_file(spec["files"][1])
    with tokenizer:
        encoder = Tokenizer.from_str(data.decode("utf-8"))
    encoder.no_padding()
    encoder.no_truncation()
    inputs = {item.name for item in session.get_inputs()}
    if inputs not in ({"input_ids", "attention_mask"}, {"input_ids", "attention_mask", "token_type_ids"}):
        raise ValueError("Invalid semantic retrieval inputs.")

    def vector(text, *, query=False):
        encoded = encoder.encode(text)
        length = len(encoded.ids)
        if not 0 < length <= 256:
            # Do not remove tokens that could change the meaning of a request.
            if query:
                raise EmbeddingInputLimit()
            raise ValueError("The capability description exceeds the embedding input limit.")
        if not all(encoded.attention_mask) or encoded.overflowing:
            raise ValueError("Invalid semantic retrieval tokens.")
        ids = np.asarray([encoded.ids], dtype=np.int64)
        args = {"input_ids": ids, "attention_mask": np.ones_like(ids),
                "token_type_ids": np.zeros_like(ids)}
        hidden, = session.run(None, {name: args[name] for name in inputs})
        if hidden.shape != (1, length, 384):
            raise ValueError("Invalid semantic retrieval vector shape.")
        features = hidden[0].mean(axis=0)
        scale = np.linalg.norm(features)
        if not np.isfinite(scale) or not scale:
            raise ValueError("Invalid semantic retrieval vector.")
        return features / scale

    query = vector(request["text"], query=True)

    def similarity(tool):
        return float(vector(retrieval_text(tool)) @ query)

    return sorted(request["tools"], key=similarity, reverse=True)[:request["limit"]]


def complete(engine, weights, request):
    text, number, floats = c.c_char_p, c.c_int, c.POINTER(c.c_float)
    for name, args, result in (
        ("cactus_set_threads", [number], None),
        ("cactus_load", [text, c.c_uint64], number),
        ("cactus_embed", [text, floats, number, floats, number], number),
        ("cactus_init", [text, text, text], number),
        ("cactus_complete", [text, floats, number, number, text, number], number),
        ("cactus_reset", [], None),
    ):
        fn = getattr(engine, name)
        fn.argtypes, fn.restype = args, result
    engine.cactus_set_threads(request["threads"])
    if engine.cactus_load(weights, len(weights)) < 0:
        raise ValueError("The CPU model did not load.")
    try:
        tools = request["tools"] if "embedding" in request else rank(engine, request)
        schema = json.dumps(tools, ensure_ascii=False, separators=(",", ":")).encode()
        if len(schema) > 16384:
            raise ValueError("The local schemas exceed the size limit.")
        if engine.cactus_init(b"", schema, None) < 0:
            raise ValueError("The model rejected the tools.")
        output = c.create_string_buffer(65536)
        if engine.cactus_complete(request["text"].encode(), None, 0, request["tokens"], output, len(output)) < 0:
            raise ValueError("The model could not propose a tool.")
        return {"offered": [tool["name"] for tool in tools], "raw": output.value.decode()}
    finally:
        engine.cactus_reset()


def apply_limits(request):
    if os.name != "nt":
        import resource
        limits = [(resource.RLIMIT_CPU, request["cpu_seconds"]), (resource.RLIMIT_CORE, 0)]
        if sys.platform.startswith("linux"):
            limits.append((resource.RLIMIT_AS, request["memory_bytes"]))
        # macOS has large virtual address reservations for system libraries.
        # Its parent monitors resident memory instead of capping that map.
        for kind, limit in limits:
            soft, hard = resource.getrlimit(kind)
            limit = min([limit] + [v for v in (soft, hard) if v != resource.RLIM_INFINITY])
            resource.setrlimit(kind, (limit, limit))
    if hasattr(os, "sched_getaffinity"):
        cpus = sorted(os.sched_getaffinity(0))
        os.sched_setaffinity(0, cpus[:request["threads"]])
    elif os.name == "nt":
        from ctypes import wintypes
        kernel = c.WinDLL("kernel32", use_last_error=True, winmode=0x00000800)
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        mask, system = c.c_size_t(), c.c_size_t()
        process = kernel.GetCurrentProcess()
        kernel.GetProcessAffinityMask.argtypes = [wintypes.HANDLE, c.POINTER(c.c_size_t), c.POINTER(c.c_size_t)]
        kernel.SetProcessAffinityMask.argtypes = [wintypes.HANDLE, c.c_size_t]
        if not kernel.GetProcessAffinityMask(process, c.byref(mask), c.byref(system)) or not mask.value:
            raise OSError("Cannot determine the Cactus CPU affinity.")
        allowed, selected = mask.value, 0
        for _ in range(request["threads"]):
            bit = allowed & -allowed
            selected |= bit
            allowed -= bit
        if not kernel.SetProcessAffinityMask(process, selected):
            raise OSError("Cannot limit the Cactus CPU affinity.")


def parent_lifetime():
    # The parent holds the pipe open until exit. No native library handles
    # or callbacks cross this pipe. EOF also covers parent death on macOS.
    try:
        os.read(0, 1)
    finally:
        os._exit(1)


def main():
    # The parent sends this frame only after process containment is ready.
    frame = sys.stdin.buffer.readline(262146)
    if not frame.endswith(b"\n") or len(frame) > 262145:
        raise ValueError("Invalid worker request.")
    request = json.loads(frame)
    if os.name != "nt":
        directory = Path(".").stat()
        if directory.st_uid != os.getuid() or directory.st_mode & 0o077:
            raise ValueError("The Cactus directory is not private.")
    apply_limits(request)
    threading.Thread(target=parent_lifetime, daemon=True).start()
    # Keep native stdout out of the private protocol and user diagnostics.
    protocol = os.fdopen(os.dup(1), "wb")
    null = os.open(os.devnull, os.O_WRONLY)
    os.dup2(null, 1)
    os.close(null)

    if "embedding" in request:
        try:
            request["tools"] = semantic_rank(request)
        except EmbeddingInputLimit:
            with protocol:
                protocol.write(json.dumps({"embedding_error": "input_limit"}).encode())
            return

    # Read the exact publisher bytes again inside the isolated process.
    model, weights = verified_file(request["weights"])
    with model:
        library, data = verified_file(request["library"])
        with library:
            del data
            path = Path.cwd() / request["library"]["name"]
            if identity(path.lstat()) != identity(os.fstat(library.fileno())):
                raise ValueError("Library changed.")
            if sys.platform.startswith("linux"):
                # Use the verified open inode, even if the name changes.
                engine = c.CDLL(f"/proc/self/fd/{library.fileno()}")
            elif os.name == "nt":
                # Only the trusted system directory may supply dependencies.
                engine = c.CDLL(str(path), winmode=0x00000800)
            else:
                engine = c.CDLL("./" + request["library"]["name"])
            result = complete(engine, weights, request)
    with protocol:
        protocol.write(json.dumps(result, ensure_ascii=False).encode())


if __name__ == "__main__":
    try:
        main()
    except BaseException:
        os._exit(1)
    os._exit(0)
