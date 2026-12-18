MISSING_TOKENS = {"", "na", "null", "none", "nan"}

SCHEMA = {
    "subscriber_id": {"type": "str", "required": True},
    "plan_id": {
        "type": "str",
        "required": True,
        "allowed": ["P01", "P02", "P03", "P04", "P05", "P06", "P07", "P08"],
    },
    "contract": {
        "type": "str",
        "required": True,
        "allowed": ["month-to-month", "one-year", "two-year"],
    },
    "tenure_months": {"type": "int", "required": True, "min": 1, "max": 72},
    "monthly_charges_inr": {"type": "float", "required": True, "min": 1, "max": 3000},
    "support_calls_30d": {"type": "int", "required": True, "min": 0, "max": 20},
    "autopay": {"type": "str", "required": True, "allowed": ["Yes", "No"]},
}


def is_missing(value) -> bool:
    if value is None:
        return True
    if isinstance(value, float) and value != value:  # NaN check
        return True
    return str(value).strip().lower() in MISSING_TOKENS


def safe_int(value):
    try:
        if isinstance(value, bool):
            return None
        text = str(value).strip()
        if text == "":
            return None
        return int(text)
    except (ValueError, TypeError):
        return None


def safe_float(value):
    try:
        if isinstance(value, bool):
            return None
        text = str(value).strip()
        if text == "":
            return None
        num = float(text)
        if num != num:  # NaN check
            return None
        return num
    except (ValueError, TypeError):
        return None


def validate_record(record: dict, schema: dict = SCHEMA) -> list[tuple[str, str]]:
    violations = []

    for field, rules in schema.items():
        value = record.get(field)

        # 1. required
        if rules.get("required") and is_missing(value):
            violations.append((field, "required"))
            continue

        if is_missing(value):
            continue

        # 2. type
        expected_type = rules.get("type")
        parsed_value = value

        if expected_type == "int":
            parsed_value = safe_int(value)
            if parsed_value is None:
                violations.append((field, "type"))
                continue
        elif expected_type == "float":
            parsed_value = safe_float(value)
            if parsed_value is None:
                violations.append((field, "type"))
                continue
        elif expected_type == "str":
            parsed_value = str(value)

        # 3. min
        if "min" in rules and parsed_value < rules["min"]:
            violations.append((field, "min"))

        # 4. max
        if "max" in rules and parsed_value > rules["max"]:
            violations.append((field, "max"))

        # 5. allowed (strict match — no cleaning/lowercasing)
        if "allowed" in rules and parsed_value not in rules["allowed"]:
            violations.append((field, "allowed"))

    return violations
