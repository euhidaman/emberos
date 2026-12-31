"""Ordered, device-local speech preferences for setup and recognition."""
import argparse
import json
import os
import re
import sys
import tempfile

from emberos.config import ROOT_DIR
from emberos.model_catalog import ModelError, plain_path, read_json_file, regular_file

PREFERENCES = ROOT_DIR / "config" / "voice-languages.json"


def parse_codes(text):
    if not isinstance(text, str) or len(text) > 240:
        raise ValueError("Use at most 240 characters for the language list.")
    codes = []
    for item in text.split(","):
        code = item.strip().lower().replace("_", "-")
        if not re.fullmatch(r"[a-z]{2,3}(?:-[a-z0-9]{1,8})*", code) or len(code) > 32:
            raise ValueError("Use language codes separated by commas, for example en, fr, es.")
        if code not in codes:
            codes.append(code)
    return tuple(codes)


def read_preferences(path=PREFERENCES):
    try:
        path.lstat()
    except FileNotFoundError:
        return ()
    values = read_json_file(path)
    if not isinstance(values, list) or not all(isinstance(code, str) for code in values):
        raise ValueError("Check the local language list.")
    return parse_codes(",".join(values))


def save_preferences(text, path=PREFERENCES):
    codes = parse_codes(text)
    plain_path(path.parent)
    try:
        regular_file(path)
    except FileNotFoundError:
        pass
    stream = tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False)
    try:
        with stream:
            json.dump(codes, stream)
            stream.write("\n")
        os.replace(stream.name, path)
    except BaseException:
        try:
            os.unlink(stream.name)
        except FileNotFoundError:
            pass
        raise


def choose_language(preferred, available):
    """Match an exact code first, then the base language of a regional preference."""
    codes = {code.lower().replace("_", "-"): code for code in available}
    for request in preferred:
        tag = request.lower().replace("_", "-")
        if tag in codes:
            return codes[tag]
        base = tag.partition("-")[0]
        if base in codes:
            return codes[base]
        if tag == base:
            for code in available:
                if code.lower().replace("_", "-").startswith(base + "-"):
                    return code
    raise ValueError("No preferred language matches this pack. Check the language codes or select another pack.")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Set the preferred languages for local speech recognition.")
    parser.add_argument("--languages", default=os.environ.get("EMBEROS_SETUP_LANGUAGES"))
    args = parser.parse_args(argv)
    text = args.languages
    try:
        while text is None and sys.stdin is not None and sys.stdin.isatty():
            print("Which languages do you prefer for speech recognition?")
            print("Enter codes in order of preference, for example en, fr, es. Press Enter to keep the current choice.")
            try:
                text = input("Languages: ")
            except EOFError:
                return 0
            if text.strip():
                try:
                    parse_codes(text)
                except ValueError as exc:
                    print(exc, file=sys.stderr)
                    text = None
        if text and text.strip():
            save_preferences(text)
            print("EmberOS saved your speech preferences on this device.")
    except (ValueError, ModelError, OSError) as exc:
        print(f"Cannot save speech preferences. {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
