def display_order_number(value: str | int) -> str:
    number = str(value)
    _, separator, sequence = number.rpartition("-")
    if separator and sequence.isascii() and sequence.isdecimal():
        return sequence
    return number
