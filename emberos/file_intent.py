"""Parse an organization request without asking the model to choose a path."""
import re
from emberos.known_folders import user_folder

VERB = r"\b(?:organi[sz]e|sort|group|categorise|categorize|arrange)\b"
OBJECT = r"\b(?:files?|folders?|director(?:y|ies)|downloads|documents|desktop|pictures)\b"
KNOWN = r"\b(Downloads|Documents|Desktop|Pictures)\b"
START = r"(?:[A-Za-z]:[\\/]|\\\\|/)"
PATH = re.compile(r'''(?:"(?P<double>[^"]+)"|'(?P<single>[^']+)'|(?<!\S)(?P<bare>'''
                  + START + r'''[^\r\n"<>|]*?)(?=\s+(?:by\s+(?:file\s+)?(?:type|extension|content|topic)s?|please|and\s|(?:can|could|would)\s+you|(?:organi[sz]e|sort|group)\b)|[,?!]|$))''', re.I)
HELP = ('Please specify one folder and what to do. For example: '
        'organize files by type in "D:\\TestEmber". No files were changed.')


def organize_request(text):
    matches = list(PATH.finditer(text))
    words = PATH.sub(" ", text)
    if not re.search(VERB, words, re.I) or not re.search(OBJECT, words, re.I):
        return None
    if re.search(r"\b(?:not|never|don't|except|excluding|only|delete|rename|instead)\b", words, re.I):
        return "", True
    if re.search(r"\bby\s+(?!file\s+types?\b|types?\b|extensions?\b|content\b|topic\b)\w+", words, re.I):
        return "", True
    by_type = not re.search(r"\b(?:smart|content|topic|related|similar)\b", words, re.I)
    if len(matches) == 1:
        folder = next(value for value in matches[0].groups() if value is not None).strip()
        if re.match(START, folder):
            return folder, by_type
    if not matches:
        known = re.findall(KNOWN, words, re.I)
        if re.search(r"[\\\\/:]", words):
            return "", by_type  # A relative or malformed path is not a known folder.
        if len(known) == 1 and not re.search(r"\b\w+\s+folder\s+(?:in|under)\b", words, re.I):
            try:
                return user_folder(known[0].title()), by_type
            except OSError:
                return "", by_type
        if not by_type and not re.search(START, text):
            return None  # Preserve the existing resolver for named subfolders.
    return "", by_type


def looks_like_file_action(text):
    action = re.search(VERB + r"|\b(?:move|copy|rename|remove|delete|extract|unpack|zip|compress|tidy|clean|relocate|transfer|list|merge|split|find|shuffle|rearrange|tidy up|reorder|archive|backup)\b", text, re.I)
    file_ref = re.search(OBJECT, text, re.I) or re.search(START, text) or re.search(r"\b\w+\.\w{1,8}\b", text)
    if not file_ref:
        return False
    if action or re.search(r"\b(?:put|send|collect|separate|clear|erase|reorgani[sz]e|pack|paste|cut|duplicate|reclassify|distribute)\b", text, re.I):
        return True
    # Unknown imperative with an explicit file/folder target should not become a model tool call.
    if re.search(r"\b(?:files?|folders?|directories)\b", text, re.I):
        return not re.match(r"\s*(?:what|why|how (?:do|does|are|is)|who|when|tell me about|explain)\b", text, re.I)
    return False
