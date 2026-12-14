"""Tiny DAX parser: just enough DAX to recognise the patterns the rule library translates.

Produces a tree of plain dicts ("nodes"):
    {"t": "num", "v": "10"}            {"t": "str", "v": "West"}         {"t": "bool", "v": True}
    {"t": "col", "table": "sales", "name": "amount"}                    sales[amount] / 'Sales'[amount]
    {"t": "ref", "name": "Total Sales"}                                  [Total Sales]
    {"t": "table", "name": "sales"}                                      bare table name
    {"t": "call", "name": "SUM", "args": [...]}                          function call (name upper-cased)
    {"t": "bin", "op": "+", "l": node, "r": node}    {"t": "neg", "e": node}    {"t": "list", "items": [...]}
    {"t": "let", "vars": [[name, node], ...], "body": node}              VAR name = ... RETURN ...
    {"t": "var", "name": "total"}                                        a use of a VAR inside its block
Anything it does not understand (unknown syntax) raises DaxSyntaxError: that is "no rule", never a guess.
"""

import re


class DaxSyntaxError(Exception):
    pass


TOKEN = re.compile(r"""
    (?P<ws>\s+)
  | (?P<comment>//[^\n]*|--[^\n]*|/\*.*?\*/)
  | (?P<num>\d+(?:\.\d+)?(?:[eE][+-]?\d+)?|\.\d+)
  | (?P<str>"(?:[^"]|"")*")
  | (?P<qcol>'(?:[^']|'')+'\s*\[[^\]]+\])
  | (?P<qtable>'(?:[^']|'')+')
  | (?P<col>[A-Za-z_]\w*\s*\[[^\]]+\])
  | (?P<ref>\[[^\]]+\])
  | (?P<ident>[A-Za-z_][\w.]*)
  | (?P<op>&&|\|\||<=|>=|<>|==|[-+*/^&=<>(),{}])
""", re.VERBOSE | re.DOTALL)
COMPARE = {"=", "==", "<>", "<", ">", "<=", ">="}


def tokenize(text: str) -> list[tuple[str, str]]:
    tokens, pos = [], 0
    while pos < len(text):
        m = TOKEN.match(text, pos)
        if not m:
            raise DaxSyntaxError(f"unexpected character {text[pos]!r} at {pos}")
        pos = m.end()
        if m.lastgroup not in ("ws", "comment"):
            tokens.append((m.lastgroup, m.group()))
    return tokens


def split_col(text: str) -> tuple[str, str]:
    """"'My Table' [col]" or "sales[col]" -> (table, col)."""
    table, _, rest = text.rpartition("[")
    table = table.strip()
    if table.startswith("'"):
        table = table[1:-1].replace("''", "'")
    return table, rest[:-1].strip()


class Parser:
    def __init__(self, text: str):
        self.tokens = tokenize(text)
        self.i = 0
        self.scopes: list[set[str]] = []  # VAR names visible here (innermost block last)

    def peek(self, offset: int = 0) -> tuple[str, str] | None:
        j = self.i + offset
        return self.tokens[j] if j < len(self.tokens) else None

    def is_op(self, *ops: str) -> bool:
        tok = self.peek()
        return tok is not None and tok[0] == "op" and tok[1] in ops

    def is_word(self, word: str) -> bool:
        tok = self.peek()
        return tok is not None and tok[0] == "ident" and tok[1].upper() == word

    def take(self) -> tuple[str, str]:
        tok = self.peek()
        if tok is None:
            raise DaxSyntaxError("unexpected end of expression")
        self.i += 1
        return tok

    def expect(self, op: str) -> None:
        if not self.is_op(op):
            raise DaxSyntaxError(f"expected {op!r}, got {self.peek()}")
        self.i += 1

    def parse(self) -> dict:
        node = self.or_()
        if self.peek() is not None:
            raise DaxSyntaxError(f"unexpected token {self.peek()}")
        return node

    def binary(self, next_level, ops) -> dict:
        node = next_level()
        while self.is_op(*ops):
            op = self.take()[1]
            node = {"t": "bin", "op": op, "l": node, "r": next_level()}
        return node

    def or_(self):
        return self.binary(self.and_, ("||",))

    def and_(self):
        return self.binary(self.compare, ("&&",))

    def compare(self):
        node = self.concat()
        if self.is_op(*COMPARE):
            op = self.take()[1]
            return {"t": "bin", "op": op, "l": node, "r": self.concat()}
        if self.is_word("IN"):
            self.take()
            return {"t": "bin", "op": "IN", "l": node, "r": self.concat()}
        return node

    def concat(self):
        return self.binary(self.add, ("&",))

    def add(self):
        return self.binary(self.mul, ("+", "-"))

    def mul(self):
        return self.binary(self.unary, ("*", "/"))

    def unary(self):
        if self.is_op("-"):
            self.take()
            return {"t": "neg", "e": self.unary()}
        if self.is_op("+"):
            self.take()
            return self.unary()
        if self.is_word("NOT") and not (self.peek(1) and self.peek(1) == ("op", "(")):
            self.take()
            return {"t": "call", "name": "NOT", "args": [self.unary()]}
        node = self.primary()
        if self.is_op("^"):
            self.take()
            node = {"t": "bin", "op": "^", "l": node, "r": self.unary()}
        return node

    def primary(self):
        kind, value = self.take()
        if kind == "num":
            return {"t": "num", "v": value}
        if kind == "str":
            return {"t": "str", "v": value[1:-1].replace('""', '"')}
        if kind in ("col", "qcol"):
            table, name = split_col(value)
            return {"t": "col", "table": table, "name": name}
        if kind == "ref":
            return {"t": "ref", "name": value[1:-1].strip()}
        if kind == "qtable":
            return {"t": "table", "name": value[1:-1].replace("''", "'")}
        if kind == "ident":
            upper = value.upper()
            if upper == "VAR":
                return self.let()
            if upper == "RETURN":
                raise DaxSyntaxError("RETURN without VAR")
            if self.is_op("("):
                return {"t": "call", "name": upper, "args": self.args()}
            if upper in ("TRUE", "FALSE"):
                return {"t": "bool", "v": upper == "TRUE"}
            if any(value in scope for scope in self.scopes):
                return {"t": "var", "name": value}
            return {"t": "table", "name": value}
        if (kind, value) == ("op", "("):
            node = self.or_()
            self.expect(")")
            return node
        if (kind, value) == ("op", "{"):
            items = [] if self.is_op("}") else [self.or_()]
            while self.is_op(","):
                self.take()
                items.append(self.or_())
            self.expect("}")
            return {"t": "list", "items": items}
        raise DaxSyntaxError(f"unexpected token {value!r}")

    def let(self) -> dict:
        """VAR a = ... [VAR b = ...] RETURN body (the first VAR is already taken)."""
        self.scopes.append(set())
        variables = []
        while True:
            kind, name = self.take()
            if kind != "ident" or name.upper() in ("VAR", "RETURN"):
                raise DaxSyntaxError(f"bad VAR name {name!r}")
            self.expect("=")
            variables.append([name, self.or_()])   # a VAR may use the VARs defined before it
            self.scopes[-1].add(name)
            if self.is_word("VAR"):
                self.take()
                continue
            if not self.is_word("RETURN"):
                raise DaxSyntaxError("VAR block without RETURN")
            self.take()
            break
        body = self.or_()
        self.scopes.pop()
        return {"t": "let", "vars": variables, "body": body}

    def args(self) -> list[dict]:
        self.expect("(")
        args = []
        if not self.is_op(")"):
            args.append(self.or_())
            while self.is_op(","):
                self.take()
                args.append(self.or_())
        self.expect(")")
        return args


def parse(text: str) -> dict:
    """Parse a measure expression (without the 'Name =' prefix)."""
    return Parser(text).parse()
