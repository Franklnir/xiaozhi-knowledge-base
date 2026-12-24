"""Calculator service for math operations."""
import ast
import math
import operator
import re
from typing import Any, Dict


_BINARY_OPERATORS = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
    ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv, ast.Pow: operator.pow,
}
_CONSTANTS = {"pi": math.pi, "e": math.e}
_FUNCTIONS = {
    "abs": abs, "round": round, "min": min, "max": max, "sum": sum,
    "pow": operator.pow, "int": int, "float": float, "sqrt": math.sqrt,
    "sin": math.sin, "cos": math.cos, "tan": math.tan, "log": math.log,
    "log10": math.log10, "ceil": math.ceil, "floor": math.floor,
}
_MATH_NAMES = set(_FUNCTIONS) - {"abs", "round", "min", "max", "sum", "int", "float"}
_MATH_NAMES.update(_CONSTANTS)
_WORDS = {
    "kali": "*", "x": "*", "bagi": "/", "tambah": "+", "kurang": "-",
    "pangkat": "**", "akar": "sqrt", "ln": "log",
}


def _bounded_number(value):
    if type(value) not in (int, float) or not math.isfinite(value) or abs(value) > 1e100:
        raise ValueError
    return value


def _power(base, exponent):
    if abs(exponent) > 100:
        raise ValueError
    return _bounded_number(operator.pow(base, exponent))


def _evaluate(node):
    if isinstance(node, ast.Constant):
        return _bounded_number(node.value)
    if isinstance(node, ast.UnaryOp) and type(node.op) in (ast.UAdd, ast.USub):
        value = _evaluate(node.operand)
        return value if isinstance(node.op, ast.UAdd) else -value
    if isinstance(node, ast.BinOp) and type(node.op) in _BINARY_OPERATORS:
        left, right = _evaluate(node.left), _evaluate(node.right)
        if isinstance(node.op, ast.Pow):
            return _power(left, right)
        return _bounded_number(_BINARY_OPERATORS[type(node.op)](left, right))
    if isinstance(node, ast.Name) and node.id in _CONSTANTS:
        return _CONSTANTS[node.id]
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.keywords:
        name = node.func.id
        if name not in _FUNCTIONS:
            raise ValueError
        if name in {"sum", "min", "max"} and len(node.args) == 1 and isinstance(node.args[0], (ast.List, ast.Tuple)):
            args = [[_evaluate(item) for item in node.args[0].elts]]
        else:
            args = [_evaluate(arg) for arg in node.args]
        if name == "pow":
            return _power(*args)
        if name == "round" and len(args) == 2 and abs(args[1]) > 100:
            raise ValueError
        return _bounded_number(_FUNCTIONS[name](*args))
    raise ValueError


def safe_eval(expression: str) -> Dict[str, Any]:
    """Evaluate bounded arithmetic and allowlisted numeric functions."""
    expression = expression.strip()
    if not expression:
        return {"success": False, "error": "Ekspresi kosong"}
    if len(expression) > 512:
        return {"success": False, "error": "Ekspresi terlalu panjang"}
    if "#" in expression:
        return {"success": False, "error": "Ekspresi matematika tidak valid."}

    expression = re.sub(r"^(?:berapa(?: hasil(?: dari)?)?|hitung(?:kan)?)\s+", "", expression.lower()).rstrip(" ?")
    conversion = re.fullmatch(
        r"(?:(?:konversi|convert)\s+)?([+-]?\d+(?:[.,]\d+)?(?:e[+-]?\d+)?)\s*([a-z]+)\s+(?:ke|to|in|menjadi)\s+([a-z]+)",
        expression,
    )
    if conversion:
        value, source, target = conversion.groups()
        value = float(value.replace(",", "."))
        if not math.isfinite(value) or abs(value) > 1e100:
            return {"success": False, "error": "Nilai konversi melebihi batas."}
        return convert_unit(value, source, target)
    expression = re.sub(r"akar\s+(?:dari\s+)?([+-]?\d+(?:[.,]\d+)?)", r"sqrt(\1)", expression)
    expression = re.sub(r"(\d+(?:\.\d+)?)\s*%(\s*dari\s+)?",
                        lambda match: f"({match[1]}/100)" + (" * " if match[2] else ""), expression)
    expression = expression.translate(str.maketrans({"×": "*", "÷": "/", "−": "-", "^": "**"}))
    expression = re.sub(r"(?<=\d)\s*x\s*(?=\d)", "*", expression)
    expression = re.sub(r"\b(?:" + "|".join(_WORDS) + r")\b", lambda match: _WORDS[match[0]], expression)
    expression = re.sub(r"\bmath\.([a-z][a-z0-9]*)\b", lambda match: match[1] if match[1] in _MATH_NAMES else match[0], expression)
    try:
        parsed = ast.parse(expression.strip(), mode="eval")
        if sum(1 for _ in ast.walk(parsed)) > 100:
            raise ValueError
        result = _evaluate(parsed.body)
    except ZeroDivisionError:
        return {"success": False, "error": "Tidak bisa dibagi dengan nol"}
    except (SyntaxError, ValueError, TypeError, OverflowError, RecursionError):
        return {"success": False, "error": "Ekspresi matematika tidak valid atau melebihi batas."}

    if isinstance(result, float):
        result = int(result) if result.is_integer() else round(result, 10)
    return {"success": True, "expression": expression, "result": result, "message": f"Hasil: {result}"}


_UNIT_ALIASES = {
    # Length
    "millimeter": "mm", "millimeters": "mm", "milimeter": "mm",
    "centimeter": "cm", "centimeters": "cm", "sentimeter": "cm",
    "decimeter": "dm", "desimeter": "dm",
    "meter": "m", "meters": "m",
    "dekameter": "dam", "hektometer": "hm",
    "kilometer": "km", "kilometers": "km", "kms": "km",
    "inch": "in", "inches": "in", "inci": "in",
    "foot": "ft", "feet": "ft", "kaki": "ft",
    "yard": "yd", "yards": "yd",
    "miles": "mile", "mil": "mile", "mi": "mile",
    # Weight
    "milligram": "mg", "miligram": "mg",
    "gram": "g", "grams": "g", "gr": "g",
    "kilogram": "kg", "kilograms": "kg", "kilo": "kg",
    "tonne": "ton", "tonnes": "ton",
    "ounce": "oz", "ounces": "oz",
    "pound": "lb", "pounds": "lb", "lbs": "lb", "pon": "lb",
    # Temperature
    "celsius": "c", "celcius": "c",
    "fahrenheit": "f",
    "kelvin": "k",
}

_LENGTH_TO_METERS = {
    "mm": 0.001,
    "cm": 0.01,
    "dm": 0.1,
    "m": 1.0,
    "dam": 10.0,
    "hm": 100.0,
    "km": 1000.0,
    "in": 0.0254,
    "ft": 0.3048,
    "yd": 0.9144,
    "mile": 1609.344,
}

_WEIGHT_TO_GRAMS = {
    "mg": 0.001,
    "g": 1.0,
    "ons": 100.0,
    "kg": 1000.0,
    "ton": 1_000_000.0,
    "oz": 28.349523125,
    "lb": 453.59237,
}

_TEMPERATURE_UNITS = {"c", "f", "k"}


def _normalize_unit(unit: str) -> str:
    clean = (unit or "").strip().lower()
    return _UNIT_ALIASES.get(clean, clean)


def _format_unit_number(value: float):
    if isinstance(value, float) and math.isfinite(value):
        if value.is_integer():
            return int(value)
        rounded = round(value, 10)
        return int(rounded) if float(rounded).is_integer() else rounded
    return value


def convert_unit(value: float, from_unit: str, to_unit: str) -> Dict[str, Any]:
    """Convert between length, weight, and temperature units via base units."""
    src = _normalize_unit(from_unit)
    dst = _normalize_unit(to_unit)

    try:
        if src == dst and (src in _LENGTH_TO_METERS or src in _WEIGHT_TO_GRAMS or src in _TEMPERATURE_UNITS):
            raw_result = float(value)
        elif src in _LENGTH_TO_METERS and dst in _LENGTH_TO_METERS:
            raw_result = (float(value) * _LENGTH_TO_METERS[src]) / _LENGTH_TO_METERS[dst]
        elif src in _WEIGHT_TO_GRAMS and dst in _WEIGHT_TO_GRAMS:
            raw_result = (float(value) * _WEIGHT_TO_GRAMS[src]) / _WEIGHT_TO_GRAMS[dst]
        elif src in _TEMPERATURE_UNITS and dst in _TEMPERATURE_UNITS:
            if src == "c":
                celsius = float(value)
            elif src == "f":
                celsius = (float(value) - 32.0) * 5.0 / 9.0
            else:
                celsius = float(value) - 273.15

            if dst == "c":
                raw_result = celsius
            elif dst == "f":
                raw_result = celsius * 9.0 / 5.0 + 32.0
            else:
                raw_result = celsius + 273.15
        else:
            return {"success": False, "error": f"Konversi {from_unit} → {to_unit} tidak didukung"}

        if not math.isfinite(raw_result) or abs(raw_result) > 1e100:
            return {"success": False, "error": "Nilai konversi melebihi batas."}

        result = _format_unit_number(raw_result)
        from_fmt = _format_unit_number(float(value))
        return {
            "success": True,
            "from": f"{from_fmt} {src}",
            "to": f"{result} {dst}",
            "result": result,
            "message": f"Hasil: {from_fmt} {src} = {result} {dst}",
        }
    except Exception as e:
        return {"success": False, "error": str(e)}
