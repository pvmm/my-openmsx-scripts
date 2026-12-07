#!/usr/bin/env python3
"""Convert the Glass Z80 assembly syntax used by hid.asm to SDASZ80 syntax."""

import argparse
import re
from pathlib import Path


SYMBOL_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_.]*")
HEX_RE = re.compile(r"#([0-9A-Fa-f]+)\b")
BINARY_RE = re.compile(r"\b([01]+)b\b")
PERCENT_BINARY_RE = re.compile(r"%([01]+)\b")
REGISTER_RE = re.compile(
    r"\s*(?:a|b|c|d|e|h|l|af|bc|de|hl|sp|ix|iy|i|r)\s*",
    re.IGNORECASE,
)
EQUATE_LABEL_RE = re.compile(
    r"^(\s*)([A-Za-z_][A-Za-z0-9_.]*)\s*:\s*equ\b(.*)$", re.IGNORECASE
)
ORG_RE = re.compile(
    r"^\s*org\s+(#[0-9A-Fa-f]+|[A-Za-z_][A-Za-z0-9_.]*)\s*(.*)$", re.IGNORECASE
)
PROC_RE = re.compile(
    r"^(\s*)([A-Za-z_][A-Za-z0-9_.]*)\s*:\s*proc\b(.*)$", re.IGNORECASE
)
ENDP_RE = re.compile(r"^\s*endp\b", re.IGNORECASE)
LABEL_RE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_.]*)\s*:")
LABEL_WITHOUT_COLON_RE = re.compile(
    r"^(\s*)([A-Za-z_][A-Za-z0-9_.]*)\s+(?=(?:ld|jr|djnz|in|out|if|db|dw)\b)(.*)$",
    re.IGNORECASE,
)
INSTRUCTION_RE = re.compile(
    r"^(?:ld|jr|djnz|in|out|if|db|dw)$",
    re.IGNORECASE,
)

# Public names used by the C code. SDASZ80 exports C symbols with a leading
# underscore; the container scopes themselves are not emitted.
PUBLIC_SYMBOLS = {
    "hid.v.controls",
    "hid.v.mouseXY",
    "hid.v.mouseDelta",
    "hid.getControls",
    "hid.update",
    "hid.initialize",
    "hid.joysticksIdle",
}
CONTAINER_SCOPES = {"hid", "hid.v"}


def public_symbol(qualified):
    return "_" + qualified.replace(".", "_")


def convert_symbol(match):
    return match.group(0).replace("._", "__").replace(".", "_")


def qualified_name(scope, name):
    return ".".join(scope + [name]) if scope else name


def normalize_label(line):
    code, separator, comment = line.partition(";")
    match = LABEL_WITHOUT_COLON_RE.match(code)
    if match and not INSTRUCTION_RE.fullmatch(match.group(2)):
        code = f"{match.group(1)}{match.group(2)}: {match.group(3)}"
    return code + (separator + comment if separator else "")


def collect_scopes(lines):
    scopes = []
    symbol_scopes = {}
    equate_values = {}
    stack = []
    for line in lines:
        code = line.partition(";")[0]
        proc = PROC_RE.match(code)
        if proc:
            parent = stack[-1] if stack else []
            scope = parent + [proc.group(2)]
            scopes.append(stack[-1] if stack else [])
            symbol_scopes.setdefault((tuple(parent), proc.group(2)), qualified_name(parent, proc.group(2)))
            stack.append(scope)
            continue

        scopes.append(stack[-1] if stack else [])
        if ENDP_RE.match(code):
            if stack:
                stack.pop()
            continue

        label = LABEL_RE.match(code)
        if label:
            current_scope = stack[-1] if stack else []
            key = (tuple(current_scope), label.group(1))
            qualified = qualified_name(current_scope, label.group(1))
            symbol_scopes.setdefault(key, qualified)
            equate = EQUATE_LABEL_RE.match(code)
            if equate:
                value = equate.group(3).strip()
                if re.fullmatch(r"(?:#)?(?:0x[0-9A-Fa-f]+|[0-9]+)", value):
                    symbol = convert_symbol(re.match(SYMBOL_RE, qualified))
                    equate_values[symbol] = int(value.lstrip("#"), 0)
    return scopes, symbol_scopes, equate_values


def convert_symbols(code, scope, symbol_scopes):
    qualified_symbols = set(symbol_scopes.values())

    def replace(match):
        symbol = match.group(0)
        if "." in symbol:
            parts = symbol.split(".")
            for size in range(len(scope), -1, -1):
                qualified = ".".join(scope[:size] + parts)
                if qualified in qualified_symbols:
                    if qualified in PUBLIC_SYMBOLS:
                        return public_symbol(qualified)
                    return convert_symbol(re.match(SYMBOL_RE, qualified))
            return convert_symbol(match)
        if symbol.startswith("_"):
            return convert_symbol(re.match(SYMBOL_RE, qualified_name(scope, symbol)))
        for size in range(len(scope), -1, -1):
            qualified = symbol_scopes.get((tuple(scope[:size]), symbol))
            if qualified:
                if qualified in PUBLIC_SYMBOLS:
                    return public_symbol(qualified)
                return convert_symbol(re.match(SYMBOL_RE, qualified))
        return symbol

    return SYMBOL_RE.sub(replace, code)


def convert_immediate_numbers(line):
    """Add SDAS immediate markers to instruction operands."""
    label_prefix = ""
    labeled = re.match(r"^(\s*[A-Za-z_][A-Za-z0-9_]*:\s*)(.*)$", line)
    if labeled:
        label_prefix, line = labeled.groups()

    instruction = re.match(r"\s*([A-Za-z]+)\b(.*)$", line)
    if not instruction:
        return label_prefix + line

    mnemonic = instruction.group(1).lower()
    operands = instruction.group(2)
    if mnemonic in {"ld"}:
        parts = operands.split(",", 1)
        if len(parts) == 2:
            destination, source = parts
            source_stripped = source.strip()
            if (
                not source_stripped.startswith("(")
                and not source_stripped.startswith("#")
                and not REGISTER_RE.fullmatch(source)
            ):
                source = format_immediate(source)
                operands = destination + "," + source
    elif mnemonic in {"add", "adc", "sbc", "sub", "and", "or", "xor", "cp"}:
        parts = operands.rsplit(",", 1)
        source = parts[-1]
        if (
            source.strip().lower() != "(hl)"
            and not source.strip().startswith("#")
            and not REGISTER_RE.fullmatch(source)
        ):
            source = format_immediate(source)
            operands = ",".join(parts[:-1] + [source])
    return label_prefix + instruction.group(0)[: instruction.start(2)] + operands


def format_immediate(operand):
    stripped = operand.strip()
    prefix = operand[: len(operand) - len(operand.lstrip())]
    suffix = operand[len(operand.rstrip()) :]
    if re.fullmatch(r"[+-]?(?:0x[0-9A-Fa-f]+|0b[01]+|\d+)", stripped):
        return f"{prefix}#{stripped}{suffix}"
    return f"{prefix}#({stripped}){suffix}"


def convert_line(line, scope=None, symbol_scopes=None, equate_values=None):
    scope = scope or []
    symbol_scopes = symbol_scopes or {}
    equate_values = equate_values or {}
    code, separator, comment = line.partition(";")
    if not code.strip():
        return line

    if ENDP_RE.match(code):
        return separator + comment if separator else ""

    proc = PROC_RE.match(code)
    if proc:
        name = qualified_name(scope, proc.group(2))
        if name in CONTAINER_SCOPES:
            return separator + comment if separator else ""
        if name in PUBLIC_SYMBOLS:
            code = f"{proc.group(1)}{public_symbol(name)}::"
        else:
            code = f"{proc.group(1)}{convert_symbol(re.match(SYMBOL_RE, name))}:"
        suffix = proc.group(3).strip()
        if suffix:
            code += " " + suffix
        return code + (separator + comment if separator else "")

    origin = ORG_RE.match(code)
    if origin:
        value = origin.group(1)
        suffix = origin.group(2)
        converted = ""
        if value.startswith("#"):
            converted += f"\t.org 0x{value[1:]}"
        else:
            converted += '\t.include "hid-ram-origin.inc"\n'
            converted += f"\t.org {value.replace('.', '_')}"
        converted = "\t.area _HID_FIXED_CODE (ABS)\n" + converted
        if suffix:
            converted += " " + suffix.lstrip()
        return converted + (separator + comment if separator else "")

    public_label = None
    label = LABEL_RE.match(code)
    if label:
        qualified = qualified_name(scope, label.group(1))
        if qualified in PUBLIC_SYMBOLS:
            public_label = public_symbol(qualified)

    equate = EQUATE_LABEL_RE.match(code)
    if equate:
        prefix, symbol, value = equate.groups()
        code = f"{prefix}{symbol} ={value}"
    else:
        code = re.sub(r"\bequ\b", "=", code, flags=re.IGNORECASE)
    code = convert_symbols(code, scope, symbol_scopes)
    if public_label:
        label = LABEL_RE.match(code)
        if label:
            code = public_label + "::" + code[label.end():]

    conditional = re.match(
        r"^(\s*(?:[A-Za-z_][A-Za-z0-9_]*:\s*)?)IF\s+"
        r"([A-Za-z_][A-Za-z0-9_.]*)\s*(==|!=|=)\s*([0-9]+)\s*$",
        code,
        re.IGNORECASE,
    )
    if conditional:
        prefix, symbol, operator, value = conditional.groups()
        symbol = symbol.replace(".", "_")
        symbol_value = equate_values.get(symbol)
        if symbol_value is not None:
            target = int(value)
            result = {
                "=": symbol_value == target,
                "==": symbol_value == target,
                "!=": symbol_value != target,
            }[operator]
            return f"{prefix}.if {int(result)}" + (separator + comment if separator else "")

    code = re.sub(r"\b(db|dw)\b", lambda m: f".{m.group(1)}", code, flags=re.IGNORECASE)
    code = re.sub(r"\bIF\b", ".if", code, flags=re.IGNORECASE)
    code = re.sub(r"\bELSE\b", ".else", code, flags=re.IGNORECASE)
    code = re.sub(r"\bENDIF\b", ".endif", code, flags=re.IGNORECASE)
    code = HEX_RE.sub(r"#0x\1", code)
    code = BINARY_RE.sub(r"#0b\1", code)
    code = PERCENT_BINARY_RE.sub(r"#0b\1", code)
    code = code.replace("$", ".")

    undocumented_dec = re.match(
        r"^(\s*(?:[A-Za-z_][A-Za-z0-9_]*:\s*)?)dec\s+(iyl|iyh)\s*$",
        code,
        re.IGNORECASE,
    )
    if undocumented_dec:
        opcode = "0x2d" if undocumented_dec.group(2).lower() == "iyl" else "0x25"
        code = f"{undocumented_dec.group(1)}.db 0xfd, {opcode}"
        if separator:
            comment = (comment + " " if comment else "") + f"dec {undocumented_dec.group(2)}"
            separator = ";"
        return code + (separator + comment if separator else "")

    code = convert_immediate_numbers(code)

    # Glass writes I/O port constants as (#xx); SDAS uses (0xxx).
    code = re.sub(r"\(#0x([0-9A-Fa-f]+)\)", r"(0x\1)", code)

    return code + (separator + comment if separator else "")


def convert(source):
    lines = [normalize_label(line) for line in source.splitlines()]
    scopes, symbol_scopes, equate_values = collect_scopes(lines)
    output = [
        convert_line(line, scope, symbol_scopes, equate_values)
        for line, scope in zip(lines, scopes)
    ]
    return "\n".join(output).rstrip("\n") + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Glass assembly input file")
    parser.add_argument("output", type=Path, help="SDASZ80 assembly output file")
    args = parser.parse_args()

    converted = convert(args.source.read_text(encoding="utf-8"))
    args.output.write_text(converted, encoding="utf-8")


if __name__ == "__main__":
    main()
