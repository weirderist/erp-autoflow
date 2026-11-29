Copy this file to site/claude_hints.md and edit it. It is added to what Claude is told when it learns a new sheet layout. Write plain facts about how YOUR buyers' sheets are laid out; do not put names, addresses or numbers from real orders here.

- po_number: the order number printed right after the label "PO Number" (on some sheets it sits on the line below the label). It is exactly 9 digits (999999999 in the masked text): use the pattern (\d{9}) and never a short number such as the "3" in "within 3 workdays".
- po_date: the "order date" printed in the box with the season (not the delivery date).
- ship_date: the date under "Delivery Date Fix".
- season: the season code in the box next to "Season", for example 999/HW 99 (keep the whole code).
- currency: the three-letter code in the CUR column. total_amount: the amount printed next to "total amount" on the last page, when it is there.
- style: the code on the "supplier item specification" line (letters, digits and dashes, no spaces), NOT the "Item no." number. Everything after that code on the line (colour words, then garment words) is not part of the style.
- colour is not needed: leave it out if it cannot be read separately.
- The size table has one row per size: use the column headed with the buyer's own name followed by "size" as the size, "quantity" as qty, "Unit Price" as unit_price.
