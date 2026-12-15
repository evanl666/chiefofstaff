"""Three public acceptance checks for the training exercise; do not change them to pass."""

# This downloadable exercise uses only the standard library, without requiring pytest.
# ruff: noqa: PT009

import unittest

import cart


class CartTotals(unittest.TestCase):
    """Check the empty cart, a single item and multiple items."""

    def test_empty_cart_is_free(self) -> None:
        """No items means no shipping or item charge."""
        self.assertEqual(cart.total_cents([]), 0)

    def test_single_item_includes_shipping(self) -> None:
        """A $12 item plus the exercise's $5 shipping costs $17."""
        self.assertEqual(cart.total_cents([1200]), 1700)

    def test_multiple_items_include_shipping_once(self) -> None:
        """A $12 item and an $8 item plus $5 shipping cost $25."""
        self.assertEqual(cart.total_cents([1200, 800]), 2500)


if __name__ == "__main__":
    unittest.main()
