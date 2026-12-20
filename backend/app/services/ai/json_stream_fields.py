"""Round 17: incremental reader for the AI tutor's streamed structured output.

qwen3:8b (Ollama, `format=<json schema>`) streams the answer as JSON text: {"answer": "...", "supplementary": "...", "suggested_questions": [...]}.
This reader is fed the raw chunks as they arrive and returns the DECODED text added to selected top-level string fields, so the UI can show the answer
while the model is still writing it. It never guesses: an escape sequence cut in half by a chunk boundary is held back until it is complete, and anything
that is not a top-level string value of a selected field (keys, numbers, nested arrays such as suggested_questions) is ignored.
The streamed text is a DRAFT: the final answer is still parsed and validated as a whole and sanitised by chat_service (citations, labels) before it is saved.
"""

_SIMPLE_ESCAPES = {'"': '"', "\\": "\\", "/": "/", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}


class JsonStringFieldStream:
    def __init__(self, fields: tuple[str, ...] = ("answer", "supplementary")) -> None:
        self._fields = set(fields)
        self._pending = ""          # undecoded tail (an incomplete escape)
        self._depth = 0             # nesting depth of objects/arrays; the top-level object is depth 1
        self._in_string = False
        self._string_is_key = False
        self._expect_key = False    # inside the top-level object, before a key
        self._key_buf: list[str] = []
        self._current_key: str | None = None
        self._capturing = False     # inside a top-level string value of a selected field
        self._high_surrogate: int | None = None

    def feed(self, chunk: str) -> list[tuple[str, str]]:
        """Returns [(field, decoded_text_added), ...] for this chunk (consecutive pieces of one field are merged)."""
        out: list[tuple[str, str]] = []

        def emit(text: str) -> None:
            if not text or self._current_key is None:
                return
            if out and out[-1][0] == self._current_key:
                out[-1] = (self._current_key, out[-1][1] + text)
            else:
                out.append((self._current_key, text))

        data = self._pending + chunk
        self._pending = ""
        i, n = 0, len(data)
        while i < n:
            c = data[i]
            if self._in_string:
                if c == "\\":
                    if i + 1 >= n:
                        self._pending = data[i:]
                        break
                    e = data[i + 1]
                    if e == "u":
                        if i + 6 > n:
                            self._pending = data[i:]
                            break
                        try:
                            code = int(data[i + 2 : i + 6], 16)
                        except ValueError:
                            code = 0xFFFD
                        i += 6
                        decoded = self._decode_unit(code)
                    else:
                        decoded = _SIMPLE_ESCAPES.get(e, e)
                        i += 2
                    self._take(decoded, emit)
                    continue
                if c == '"':
                    self._in_string = False
                    if self._string_is_key:
                        self._current_key = "".join(self._key_buf)
                        self._key_buf = []
                    else:
                        self._capturing = False
                    i += 1
                    continue
                self._take(c, emit)
                i += 1
                continue
            # outside a string
            if c == '"':
                self._in_string = True
                if self._depth == 1 and self._expect_key:
                    self._string_is_key = True
                    self._key_buf = []
                else:
                    self._string_is_key = False
                    self._capturing = self._depth == 1 and self._current_key in self._fields
            elif c in "{[":
                self._depth += 1
                if c == "{" and self._depth == 1:
                    self._expect_key = True
            elif c in "}]":
                self._depth -= 1
            elif c == ":" and self._depth == 1:
                self._expect_key = False
            elif c == "," and self._depth == 1:
                self._expect_key = True
                self._current_key = None
            i += 1
        return out

    def _decode_unit(self, code: int) -> str:
        if 0xD800 <= code <= 0xDBFF:
            self._high_surrogate = code
            return ""
        if 0xDC00 <= code <= 0xDFFF and self._high_surrogate is not None:
            full = 0x10000 + ((self._high_surrogate - 0xD800) << 10) + (code - 0xDC00)
            self._high_surrogate = None
            return chr(full)
        self._high_surrogate = None
        return chr(code)

    def _take(self, text: str, emit) -> None:
        if self._string_is_key:
            self._key_buf.append(text)
        elif self._capturing:
            emit(text)
