"""Reproduce the frozen Python 3.10 float addition order in differential tests."""


def sequential_sum(values):
    total = 0
    for value in values:
        total += value
    return total
