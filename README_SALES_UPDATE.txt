SMARTBIZ - SALES PAGE UPDATE

This update changes ONLY the Sales page template.

Changes:
1. Input Area order: Select Product, Unit Price (auto-filled), Quantity, Discount, Add to Cart.
2. Shows selected product SKU and available stock as supporting information.
3. Discount is entered per cart line in the Input Area, not in the payment details section.
4. Current Invoice / Cart table shows Unit Price, Discount and Net Total.
5. Cart table text is dark/black for readability.
6. Keeps the existing page layout, sidebar, payment method, customer fields, and invoice flow.
7. Removes the empty hidden-business-ID browser check. The backend resolves the logged-in user's business, so the Sales page no longer blocks checkout because that hidden field was blank.
8. Cart discounts are sent through the existing discount_percent API field as an equivalent percentage, preserving the existing database and backend calculation.

INSTALLATION:
- Stop the Flask server.
- Back up your existing templates/sales.html.
- Copy Smart Biz/templates/sales.html from this ZIP into your project's templates folder, replacing the old sales.html.
- Do not replace smartBiz.py and do not change the database for this page update.
- Restart Flask and hard-refresh the Sales page (Ctrl + F5).

TEST:
- Select a product and confirm Unit Price fills automatically.
- Enter quantity and a discount amount, then Add to Cart.
- Confirm cart shows the discount and net total in dark readable text.
- Confirm payment section no longer has a Discount input.
- Complete a test sale with a small quantity.

Checks performed here: JavaScript syntax check passed. Live PostgreSQL/browser testing must be performed on the user's machine.
