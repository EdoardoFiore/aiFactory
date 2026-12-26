"""Credentials in text: find them (the `secrets` gate of every run) and mask them (what the model sees).

Built in, so every run has a secret check even where gitleaks is not installed. Only lines a run adds
are checked: secrets already in a repository are its owner's business, not a reason to fail every run.
Findings name the file, the line and the kind of credential, never the value.

The recognition rules (credential-like names, placeholders, JWT, bearer and prefixed tokens, URLs with
credentials, assignments, call arguments, header lines, dotenv lines) are adapted from the secret scan
of reverse-api-engineer, https://github.com/kalil0321/reverse-api-engineer
(src/reverse_api/checks/secrets.py and vocabulary.py at 3a4443a), MIT License, Copyright (c) 2025
kalil0321. See THIRD_PARTY_NOTICES.md. Changes: line-level API over text and diffs instead of a folder of
generated files, URLs of any scheme, more token prefixes, private key blocks, masking; assigned
values must mix letters and digits, public and foreign keys, regexes and filler are not secrets.
"""
from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from urllib.parse import urlsplit

# -- vocabulary ----------------------------------------------------------------------------------
# A name reads as a credential when its last part is one of these: ACME_API_KEY, x-api-key, sessionId, APIKEY.
CREDENTIAL_WORDS = frozenset({
    "key", "token", "secret", "password", "passwd", "passphrase", "pass", "pwd", "cookie", "session", "sessionid",
    "sessid", "sid", "auth", "authorization", "bearer", "signature", "sig", "credential", "csrf", "xsrf", "jwt",
    "apikey", "secretkey", "privatekey", "accesskey"})
# Or ends with one of these, too long to end another word by chance: csrftoken, PHPSESSID, clientsecret.
CREDENTIAL_TAILS = ("token", "secret", "password", "passwd", "cookie", "sessionid", "sessid", "signature",
                    "credential", "authorization", "apikey", "secretkey", "privatekey", "accesskey")
# Cookies that anti-bot services set: cf_clearance, __cf_bm, datadome, _abck.
CAPTURED_COOKIE_NAMES = ("cfclearance", "cfbm", "datadome", "abck", "bmsz", "akbmsc", "pxhd", "pxvid", "incapses",
                         "visidincap", "reese84")
DOCUMENTATION_HOSTS = ("example.com", "example.net", "example.org")  # a URL on one of these is an example
TRIVIAL_VALUES = frozenset({"true", "false", "null", "none"})
# Whole words only, so a real value that happens to contain one, such as api.todoist.com, is still checked.
PLACEHOLDER_WORDS = frozenset({"your", "placeholder", "changeme", "replaceme", "redacted", "dummy", "fake", "sample",
                               "example", "test", "xxx"})
BINARY_EXTENSIONS = frozenset({".pyc", ".pyo", ".so", ".dll", ".dylib", ".exe", ".o", ".a", ".png", ".jpg", ".jpeg",
                               ".gif", ".webp", ".ico", ".pdf", ".zip", ".tar", ".gz", ".woff", ".woff2", ".lock"})
# Lockfiles hold integrity hashes and registry URLs, never credentials worth a failed run.
SKIPPED_NAMES = frozenset({"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "Cargo.lock", "go.sum",
                           "composer.lock", "uv.lock", "Gemfile.lock", "bun.lockb"})

# -- patterns ------------------------------------------------------------------------------------
_MIN_ENV_VALUE_LEN = 8
_MIN_LITERAL_LEN = 20
_MAX_TOKEN = 8192  # every quantifier is bounded: a line scans in linear time
_NAME_PART_RE = re.compile(r"[A-Z]{1,128}(?![a-z])|[A-Z]?[a-z]{1,128}|[0-9]{1,128}")
_ENV_VAR_NAME_RE = re.compile(r"[A-Z][A-Z0-9]{0,63}(?:_[A-Z0-9]{1,64}){1,32}")
# <token>, ‹secret:1›, ${ACME_TOKEN}, xxxx, ****, and a value cut short with an ellipsis.
_PLACEHOLDER_RE = re.compile(r"^<[^<>]{1,256}>$|^\u2039[^\u2039\u203a]{1,256}\u203a$|^\$\{[^{}]{1,256}\}$|[xX]{4}|\*{3}|"
                             r"\.\.\.|\u2026")
_NON_WORD_RE = re.compile(r"[^a-z0-9]")
# {name}, {os.environ.get('ACME_TOKEN')}, ${ACME_TOKEN}, $env:ACME_TOKEN, #{token}, %s, %(token)s
_INTERPOLATION_RE = re.compile(r"\{[^{}\n]{0,256}\}|\$[A-Za-z_{(]|#\{|%(?:[sdvq]|\(\w{1,64}\)[sdvq])")
_DOTENV_ASSIGN_RE = re.compile(r"\s{0,64}(?:export\s{1,16})?(?P<key>[A-Za-z_][A-Za-z0-9_.-]{0,255})\s{0,16}=")
_DOUBLE_QUOTED_RE = re.compile(r'"((?:[^"\\]|\\.){0,65536})"')
_SINGLE_QUOTED_RE = re.compile(r"'([^']{0,65536})'")
_INLINE_COMMENT_RE = re.compile(r"\s#")
_COOKIE_PAIR_RE = re.compile(r"\s{0,16}[A-Za-z0-9_.-]{1,128}=(?!=)")
# any scheme: database and broker URLs (postgres://user:pass@host) hold passwords more often than web ones
_URL_RE = re.compile(r"\b[a-z][a-z0-9+.-]{1,20}://[^\s\"'`<>]{1,4096}", re.IGNORECASE)
_BARE_PATH_RE = re.compile(r"^/[A-Za-z0-9._~:/-]{0,4096}$")
_MIME_TYPE_RE = re.compile(r"^(?:application|text|image|audio|video|multipart)/[A-Za-z0-9.+-]{1,128}$")
_JWT_RE = re.compile(rf"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{{10,{_MAX_TOKEN}}}\.eyJ[A-Za-z0-9_-]{{10,{_MAX_TOKEN}}}\."
                     rf"[A-Za-z0-9_-]{{10,{_MAX_TOKEN}}}")
_BEARER_RE = re.compile(rf"\bBearer\s{{1,16}}([A-Za-z0-9._~+/=%-]{{16,{_MAX_TOKEN}}})", re.IGNORECASE)
_PRIVATE_KEY_RE = re.compile(r"-----BEGIN (?:[A-Z]{1,20} ){0,3}PRIVATE KEY(?: BLOCK)?-----")
PREFIX_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("AWS access key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("GitHub token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,1024}\b")),
    ("GitHub token", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{22,1024}\b")),
    ("GitLab token", re.compile(r"\bglpat-[A-Za-z0-9_-]{20,1024}\b")),
    ("Slack token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,1024}\b")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{30,1024}\b")),
    ("API key", re.compile(r"\bsk-(?:proj-|ant-(?:api\d\d-)?)?[A-Za-z0-9_-]{20,1024}\b")),
    ("Stripe key", re.compile(r"\b(?:sk|rk)_live_[A-Za-z0-9]{16,1024}\b")),
    ("npm token", re.compile(r"\bnpm_[A-Za-z0-9]{36}\b")),
    ("Telegram bot token", re.compile(r"\b\d{8,10}:AA[A-Za-z0-9_-]{33}\b")),
)
# `NAME = "v"`, `"name": "v"`, `name: str = "v"`, `name := "v"`, `'name' => 'v'`; names are possessive (no backtracking).
_ASSIGNMENT_RE = re.compile(
    r"""(?<![A-Za-z0-9_$])(?P<name>[A-Za-z_$][A-Za-z0-9_$-]{0,127}+)["']?\]?(?::\s{0,8}[A-Za-z_][\w.\[\]|,]{0,64})?"""
    r"""\s{0,16}(?::=|=>|[:=])\s{0,16}[rRbBuUfF]{0,2}(?P<quote>["'`])""")
# `Header.Set("name", "v")`, `cookies.set('name', 'v')`, `curl_easy_setopt(curl, CURLOPT_COOKIE, "v")`.
_ARGUMENT_RE = re.compile(
    r"""(?:\(\s{0,8}(?P<name_quote>["'`])(?P<name>[A-Za-z_][A-Za-z0-9_-]{0,127}+)(?P=name_quote)|"""
    r"""\b(?P<option>CURLOPT_[A-Z0-9_]{1,64}+))\s{0,16},\s{0,16}[rRbBuUfF@$]{0,2}(?P<quote>["'`])""")
# A whole header in one string: `"X-Api-Key: v"`.
_HEADER_LINE_RE = re.compile(r"""(?P<quote>["'`])(?P<name>[A-Za-z][A-Za-z0-9_-]{0,127}+):\s{1,8}""")


@dataclass(frozen=True)
class Finding:
    """A suspected credential. No value is kept."""
    path: str
    line: int
    reason: str

    def text(self) -> str:
        return f"{self.path}:{self.line}: {self.reason}"


# -- judging values ------------------------------------------------------------------------------
def _is_placeholder(value: str) -> bool:
    low = value.lower().strip()
    if _PLACEHOLDER_RE.search(value.strip()) or low.endswith("example"):  # AWS documents AKIAIOSFODNN7EXAMPLE
        return True
    words = _NON_WORD_RE.split(low)
    squashed = low.replace("_", "").replace("-", "")
    return words[-1] == "here" or bool(PLACEHOLDER_WORDS & set(words)) or "changeme" in squashed \
        or "replaceme" in squashed


# Keys that are not secrets: public_key, publishable_key, foreign_key, primary_key.
NOT_SECRET_QUALIFIERS = frozenset({"public", "pub", "publishable", "foreign", "primary"})


def reads_as_credential(name: str) -> bool:
    parts = [p.lower() for p in _NAME_PART_RE.findall(name) if not p.isdigit()]
    if not parts or NOT_SECRET_QUALIFIERS & set(parts[:-1]):
        return False
    if parts[-1] == "id" and len(parts) > 1 and parts[-2] in ("session", "sess"):  # session_id, sessionId
        return True
    forms = {parts[-1], parts[-1].removesuffix("s")}
    if forms & CREDENTIAL_WORDS or any(f.endswith(CREDENTIAL_TAILS) for f in forms):
        return True
    return "".join(p.lower() for p in _NAME_PART_RE.findall(name)).endswith(CAPTURED_COOKIE_NAMES)


def _is_cookie_name(name: str) -> bool:
    parts = _NAME_PART_RE.findall(name)
    return bool(parts) and parts[-1].lower() in ("cookie", "cookies")


def _url_secret(url: str) -> str | None:
    """The URL's userinfo, or a credential-named parameter's value, if it looks real."""
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        userinfo = [parts.username or "", parts.password or ""]
    except ValueError:  # one that does not parse counts when it has userinfo that looks real
        info = re.split(r"[/?#]", url.partition("://")[2], maxsplit=1)[0].rpartition("@")[0]
        return info if info and _looks_like_secret(info.rpartition(":")[2] or info, _MIN_ENV_VALUE_LEN) else None
    if host in DOCUMENTATION_HOSTS or host.endswith(tuple(f".{h}" for h in DOCUMENTATION_HOSTS)) or \
            host in ("localhost", "127.0.0.1"):
        return None
    params = [pair.partition("=") for pair in f"{parts.query}&{parts.fragment}".split("&")]
    for part in userinfo:
        if _looks_like_secret(part, _MIN_ENV_VALUE_LEN):
            return part
    for name, _, value in params:
        if reads_as_credential(name) and _looks_like_secret(value, _MIN_ENV_VALUE_LEN):
            return value
    return None


def _is_credential_free_url(value: str) -> bool:
    return value.lower().startswith(("http://", "https://")) and _url_secret(value) is None


_REGEX_RE = re.compile(r"\[\^|\\[dswSDW(.\[]|\(\?|\)\*|\]\+")  # a pattern in code, not a value: [^@]+, \(, (?:
_WORDS_ONLY_RE = re.compile(r"^[A-Za-z]+(?:[-_.:/@ ][A-Za-z]+)*[;,]?$")  # stalwart-last-visited, firewall_group.id


def _looks_like_secret(value: str, min_len: int) -> bool:
    return (len(value) >= min_len and not any(c.isspace() for c in value) and not _is_placeholder(value)
            and len(set(value)) >= 6  # AAAA…=, 0000…: filler, not a key
            and not _REGEX_RE.search(value) and not ("<" in value and ">" in value)
            and not _INTERPOLATION_RE.search(value) and not _is_credential_free_url(value)
            and value.lower() not in TRIVIAL_VALUES and not _BARE_PATH_RE.match(value)
            and not _MIME_TYPE_RE.match(value.lower()))


def _mixes_letters_and_digits(value: str) -> bool:
    return any(c.isdigit() for c in value) and any(c.isalpha() for c in value)


def _literal_secret(value: str, min_len: int, *, cookie: bool, mixed: bool = False) -> str | None:
    """Judged part by part: a cookie's values, a header's words. With `mixed`, only a part with letters and digits."""
    if cookie:
        pairs = [(m.end() if (m := _COOKIE_PAIR_RE.match(part)) else 0, part) for part in value.split(";")]
        words, min_len = [part[start:].strip() for start, part in pairs], _MIN_ENV_VALUE_LEN
    else:
        words = value.split()
    for word in words:
        if mixed and (not _mixes_letters_and_digits(word) or _WORDS_ONLY_RE.match(word)):
            continue
        if _looks_like_secret(word, min_len) and not _ENV_VAR_NAME_RE.fullmatch(word):
            return word
    return None


def _named_strings(pattern: re.Pattern[str], line: str) -> Iterator[tuple[str, str]]:
    """Each name `pattern` finds on the line with the quoted string it is given, in linear time."""
    pos = 0
    while match := pattern.search(line, pos):
        end = line.find(match["quote"], match.end())
        end = len(line) if end < 0 else end
        groups = match.groupdict()
        yield groups["name"] or groups["option"], line[match.end():end]
        pos = end + 1


def _parse_dotenv_line(line: str) -> tuple[str, str] | None:
    match = _DOTENV_ASSIGN_RE.match(line)
    if match is None:
        return None
    raw = line[match.end():]
    value = raw.lstrip()
    if value.startswith('"'):
        quoted = _DOUBLE_QUOTED_RE.match(value)
    elif value.startswith("'"):
        quoted = _SINGLE_QUOTED_RE.match(value)
    else:
        return match["key"], _INLINE_COMMENT_RE.split(raw, maxsplit=1)[0].strip()
    return match["key"], quoted[1] if quoted else value[1:].strip()


def _is_dotenv_style(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return name.startswith(".env") or name.endswith(".env")


# -- lines ---------------------------------------------------------------------------------------
def match_line(line: str, *, dotenv_style: bool = False) -> tuple[str, str] | None:
    """(kind of credential, the literal found) for the first credential on the line, or None."""
    if len(line) > 20000:  # minified bundles and data blobs: only the unambiguous patterns
        line = line[:20000]
    for m in _JWT_RE.finditer(line):
        if not _is_placeholder(m[0]):
            return "JWT token", m[0]
    for m in _BEARER_RE.finditer(line):
        if not _INTERPOLATION_RE.match(line, m.end()) and _looks_like_secret(m[1], 16):
            return "Bearer token", m[1]
    for label, pattern in PREFIX_PATTERNS:
        for m in pattern.finditer(line):
            if not _is_placeholder(m[0]):
                return label, m[0]
    for m in _URL_RE.finditer(line):
        if secret := _url_secret(m[0]):
            return "URL with credentials", secret
    # A value given to a credential-like name counts only when it mixes letters and digits, as generated
    # credentials do: names, storage keys and labels (`STORAGE_KEY = 'app-last-visited'`) are words.
    # (reverse-api-engineer asks this of arguments and header lines only; in application code assignments
    # of word-like values to *_KEY names are far more common than in generated API clients.)
    for pattern in (_ASSIGNMENT_RE, _ARGUMENT_RE, _HEADER_LINE_RE):
        for name, value in _named_strings(pattern, line):
            if reads_as_credential(name) and (
                    secret := _literal_secret(value, _MIN_LITERAL_LEN, cookie=_is_cookie_name(name), mixed=True)):
                return "hardcoded credential", secret
    pair = _parse_dotenv_line(line) if dotenv_style else None
    if pair and reads_as_credential(pair[0]) and (
            secret := _literal_secret(pair[1], _MIN_ENV_VALUE_LEN, cookie=_is_cookie_name(pair[0]))):
        return "hardcoded credential", secret
    return None


_KEY_BODY_RE = re.compile(r"^[\s\"'`]*[A-Za-z0-9+/]{40,}={0,2}[\s\"'`,;\\n]*$")
TEST_PATH_RE = re.compile(r"(^|/)(tests?|__tests__|spec|fixtures?|testdata)/|(^|/)(test_[^/]+|[^/]+_test\.\w+|"
                          r"[^/]+\.(test|spec)\.\w+|conftest\.py)$")
# In tests, fixtures are made of credential-shaped values: only credentials of a real service count there.
GENERIC_KINDS = ("hardcoded credential", "URL with credentials", "Bearer token", "JWT token")


class _Lines:
    """Findings over a sequence of (line number, text) of one file, with a private key block seen across lines:
    a BEGIN ... PRIVATE KEY header counts only when key material follows (code that checks for the header
    is not a key)."""

    def __init__(self, path: str) -> None:
        self.path, self.dotenv, self.header = path, _is_dotenv_style(path), 0
        self.tests = bool(TEST_PATH_RE.search(path))
        self.found: list[Finding] = []

    def add(self, n: int, line: str) -> None:
        if self.header:
            if _KEY_BODY_RE.match(line):
                self.found.append(Finding(self.path, self.header, "private key"))
            self.header = 0
        if _PRIVATE_KEY_RE.search(line):
            self.header = n
            return
        if (m := match_line(line, dotenv_style=self.dotenv)) and not (self.tests and m[0] in GENERIC_KINDS):
            self.found.append(Finding(self.path, n, m[0]))

    def skip(self) -> None:  # a line that is not part of what is scanned breaks a key block
        self.header = 0


def scan_text(text: str, path: str = "text") -> list[Finding]:
    ls = _Lines(path)
    for n, line in enumerate(text.splitlines(), start=1):
        ls.add(n, line)
    return ls.found


def mask(text: str) -> str:
    """The text with every credential found replaced: what a model, a log or a notification may show."""
    lines = text.split("\n")
    in_key = False
    for i, line in enumerate(lines):
        if _PRIVATE_KEY_RE.search(line):
            in_key = True
            continue
        if in_key:
            if re.search(r"-----END [A-Z ]*PRIVATE KEY", line):
                in_key = False
            elif _KEY_BODY_RE.match(line) or re.match(r"^[\s\"'`]*[A-Za-z0-9+/=]{8,}[\s\"'`]*$", line):
                lines[i] = "…[masked key material]"
                continue
            else:
                in_key = False
        for _ in range(20):  # several credentials on one line
            m = match_line(line)
            if not m or m[1] not in line:
                break
            keep = m[1][:4] if len(m[1]) >= 16 else ""
            line = line.replace(m[1], keep + "…[masked]")
        lines[i] = line
    return "\n".join(lines)


def _skipped(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    dot = name.rfind(".")
    return name in SKIPPED_NAMES or (dot >= 0 and name[dot:].lower() in BINARY_EXTENSIONS) or \
        "/node_modules/" in f"/{path}" or name.endswith((".min.js", ".map"))


def scan_diff(diff: str) -> list[Finding]:
    """Credentials on the lines a unified diff adds (`git diff -U0`), with their new line numbers."""
    out: list[Finding] = []
    cur: _Lines | None = None
    n = 0
    hunk = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
    for line in diff.splitlines():
        if line.startswith("+++ "):
            if cur:
                out += cur.found
            target = line[4:].strip()
            path = target[2:] if target.startswith("b/") else target
            cur = None if target == "/dev/null" or _skipped(path) else _Lines(path)
            continue
        if line.startswith("@@"):
            m = hunk.match(line)
            n = int(m.group(1)) if m else 0
            if cur:
                cur.skip()
            continue
        if line.startswith("+"):
            if cur:
                cur.add(n, line[1:])
            n += 1
        elif line.startswith(" "):
            n += 1
            if cur:
                cur.skip()
    if cur:
        out += cur.found
    return out
