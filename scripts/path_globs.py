"""Glob matching over repository paths. Standard library only.

Paths are relative to the repository root and use "/". A pattern is anchored at the root and
matches the whole path. `*` and `?` never match "/"; `[abc]`, `[!abc]` and `[a-z]` are character
classes; `**` as a whole segment matches any number of segments ("dir/**" matches everything below
dir, not dir itself). Empty segments, an unterminated `[` and a reversed range are errors.
"""

import functools


class GlobError(ValueError):
    """A pattern is not valid."""


MAX_PATTERN_LENGTH = 512
STAR = "*"
ANY = "?"
DOUBLE = "**"


def parse_set(pattern, i):
    """Parse a bracket class starting at pattern[i] == '['; return (token, next index)."""
    j = i + 1
    negate = j < len(pattern) and pattern[j] == "!"
    if negate:
        j += 1
    members = []
    first = True
    while True:
        if j >= len(pattern):
            raise GlobError("unterminated '[' in pattern")
        c = pattern[j]
        if c == "]" and not first:
            j += 1
            break
        first = False
        if j + 2 < len(pattern) and pattern[j + 1] == "-" and pattern[j + 2] != "]":
            lo, hi = c, pattern[j + 2]
            if lo > hi:
                raise GlobError(f"invalid range {lo}-{hi} in pattern")
            members.append((lo, hi))
            j += 3
        else:
            members.append((c, c))
            j += 1
    return ("set", negate, tuple(members)), j


@functools.lru_cache(maxsize=None)
def compile_pattern(pattern):
    """Compile a glob into a tuple of segments; a segment is DOUBLE or a token tuple."""
    if len(pattern) > MAX_PATTERN_LENGTH:
        raise GlobError(f"pattern longer than {MAX_PATTERN_LENGTH} characters")
    segments = []
    tokens = []
    start = 0
    i = 0

    def close(end):
        raw = pattern[start:end]
        if not raw:
            raise GlobError("empty path segment in pattern (leading, trailing or doubled '/')")
        if raw == "**":
            if not segments or segments[-1] != DOUBLE:
                segments.append(DOUBLE)  # consecutive '**' segments collapse
        else:
            segments.append(tuple(tokens))

    while i < len(pattern):
        c = pattern[i]
        if c == "/":
            close(i)
            tokens = []
            i += 1
            start = i
        elif c == "*":
            if not tokens or tokens[-1] != STAR:
                tokens.append(STAR)
            i += 1
        elif c == "?":
            tokens.append(ANY)
            i += 1
        elif c == "[":
            token, i = parse_set(pattern, i)
            tokens.append(token)
        else:
            tokens.append(("lit", c))
            i += 1
    close(len(pattern))
    return tuple(segments)


def token_matches(token, char):
    if token == ANY:
        return char != "/"
    kind = token[0]
    if kind == "lit":
        return token[1] == char
    if char == "/":
        return False
    found = any(lo <= char <= hi for lo, hi in token[2])
    return found != token[1]


def segment_matches(tokens, text):
    """Glob match of one path segment; linear backtracking over the last '*' only."""
    t = i = 0
    star = -1
    mark = 0
    while i < len(text):
        if t < len(tokens) and tokens[t] == STAR:
            star, mark = t, i
            t += 1
        elif t < len(tokens) and token_matches(tokens[t], text[i]):
            t += 1
            i += 1
        elif star != -1:
            t = star + 1
            mark += 1
            i = mark
        else:
            return False
    while t < len(tokens) and tokens[t] == STAR:
        t += 1
    return t == len(tokens)


def matches(pattern, path):
    """Segment-wise match; iterative DP over (pattern segment, path segment), polynomial."""
    segments = compile_pattern(pattern)
    parts = path.split("/")
    n = len(parts)
    following = [j == n for j in range(n + 1)]
    for i in reversed(range(len(segments))):
        segment = segments[i]
        current = [False] * (n + 1)
        if segment == DOUBLE:
            if i == len(segments) - 1:
                for j in range(n):
                    current[j] = True  # a trailing '**' needs at least one segment
            else:
                for j in range(n, -1, -1):
                    current[j] = following[j] or (j < n and current[j + 1])
        else:
            for j in range(n):
                current[j] = following[j + 1] and segment_matches(segment, parts[j])
        following = current
    return following[0]
