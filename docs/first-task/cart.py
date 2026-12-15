"""An intentionally buggy training exercise, not production checkout code.

Prices are non-negative integer cents. A non-empty cart has flat shipping;
an empty cart must cost zero. No purchases or network requests happen here.
"""

import collections.abc

SHIPPING_CENTS = 500  # The exercise's flat $5 shipping charge, for non-empty carts only.


def total_cents(items: collections.abc.Sequence[int]) -> int:
    """Total a sized sequence of item prices in cents; an empty sequence should return zero.

    There is one deliberate bug. Give Chief the task in PROMPT.txt to fix it.
    """
    return sum(items) + SHIPPING_CENTS
